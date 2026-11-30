"""P4-A synchronous local session controller.

Only trusted local callers can supply approvals. No provider can choose
commands, worktree identity, state transitions or checkpoint acceptance.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import uuid

from .artifacts import ArtifactConflict, ArtifactStore
from .config import profile_digest
from .contracts import PatchEnvelope, ProjectProfile, RunState, VerificationReport
from .git import GitError
from .patch_engine import PatchEngine, RecoveryRequired
from .paths import reject_redirect
from .store import StateStore, StateConflict, utc_now
from .session_lock import SessionBusy, session_lock
from .verification import VerificationEngine, LocalApproval, ExecutionBlocked, approve_local
from .workspace import ManagedWorkspace, WorkspaceManager

_EDGES = {
    "INITIALIZED": {"COLLECTING_CONTEXT"},
    "COLLECTING_CONTEXT": {"VERIFYING"},
    "WAITING_FOR_PROVIDER": {"VALIDATING_PATCH", "CANCELLED", "PAUSED", "FAILED"},
    "PAUSED": {"WAITING_FOR_PROVIDER", "CANCELLED"},
    "VALIDATING_PATCH": {"CHECKPOINT_CREATED", "VERIFYING", "REPORTING"},
    "CHECKPOINT_CREATED": {"APPLYING"},
    "APPLYING": {"VERIFYING", "REPORTING"},
    "VERIFYING": {"ACCEPTING", "ROLLING_BACK", "REPORTING", "WAITING_FOR_PROVIDER", "FAILED"},
    "ACCEPTING": {"REPORTING"},
    "ROLLING_BACK": {"REPORTING"},
    "REPORTING": {"WAITING_FOR_PROVIDER", "COMPLETED", "FAILED"},
    "RECOVERY_REQUIRED": {"REPORTING"},
}
_ACTIVE = {"INITIALIZED", "COLLECTING_CONTEXT", "VALIDATING_PATCH", "CHECKPOINT_CREATED",
           "APPLYING", "VERIFYING", "ACCEPTING", "ROLLING_BACK", "REPORTING"}


class Orchestrator:
    def __init__(self, store: StateStore, manager: WorkspaceManager,
                 artifacts: ArtifactStore, verifier: VerificationEngine, lock_dir: Path):
        self.store = store
        self.manager = manager
        self.artifacts = artifacts
        self.verifier = verifier
        self.patch = verifier.patch_engine
        if self.patch.manager is not manager or self.patch.artifacts is not artifacts:
            raise ValueError("Engine components must share workspace and artifact managers")
        reject_redirect(lock_dir)
        lock_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock_dir = lock_dir.resolve(strict=True)
        self.store.initialize()
        self.artifacts.initialize()

    @contextmanager
    def _exclusive(self, session_id):
        if not re.fullmatch(r"[0-9a-f]{32}", session_id):
            raise ValueError("Invalid session ID")
        with session_lock(self.lock_dir / (session_id + ".guard")):
            legacy = self.lock_dir / (session_id + ".lock")
            if legacy.exists() or legacy.is_symlink():
                raise SessionBusy("Legacy lock requires explicit operator inspection")
            yield

    def _move(self, state, target, outcome, *, operation=False, report=None, **changes):
        if target not in _EDGES.get(state.state, set()) and not (
            target == "RECOVERY_REQUIRED" and state.state in _ACTIVE
        ):
            raise ValueError("Illegal session transition")
        next_state = RunState.model_validate({
            **state.model_dump(), **changes, "state": target,
            "pending_operation_id": uuid.uuid4().hex if operation else None,
        })
        return self.store.save(next_state, expected_revision=state.revision,
                               outcome=outcome, report=report)

    def _workspace(self, state, profile):
        origin = Path(profile.project.root).resolve(strict=True)
        token = state.worktree_id
        workspace = ManagedWorkspace(origin, origin / ".git", self.manager.worktrees / token,
                                     "automation/" + token, state.original_commit, token)
        self.manager.assert_owned(workspace)
        return workspace

    def _recover(self, session_id):
        current = self.store.get(session_id)
        if current.state in _ACTIVE or current.state in {"WAITING_FOR_PROVIDER", "PAUSED"}:
            # Retain the interrupted operation ID for operator reconciliation.
            next_state = RunState.model_validate({
                **current.model_dump(), "state": "RECOVERY_REQUIRED",
                "stop_reason": "Operation outcome requires local reconciliation",
            })
            self.store.save(next_state, expected_revision=current.revision,
                            outcome="recovery_required")

    def _evidence(self, state, profile, outcome):
        if (outcome.session_id != state.session_id or outcome.iteration != state.iteration
                or outcome.operation_id != state.pending_operation_id
                or outcome.profile_digest != state.profile_digest):
            raise RecoveryRequired("Verification evidence binding mismatch")
        if outcome.verified_tree is not None:
            actual = {check.name: check for check in outcome.checks}
            if (len(actual) != len(profile.verification.commands)
                    or len(outcome.checks) != len(actual)
                    or any(c.name not in actual or
                           (c.required and actual[c.name].status != "pass") or
                           actual[c.name].status in {"timeout", "cancelled", "blocked"}
                           for c in profile.verification.commands)):
                raise RecoveryRequired("Verification evidence lacks required checks")
        self.store.record_evidence(state, json.dumps({
            "session_id": outcome.session_id, "iteration": outcome.iteration,
            "operation_id": outcome.operation_id, "profile_digest": outcome.profile_digest,
            "tree": outcome.tree, "status": outcome.status,
            "cleanup_confirmed": outcome.cleanup_confirmed,
            "candidate_intact": outcome.candidate_intact,
            "checks": [check.model_dump(mode="json") for check in outcome.checks],
        }, sort_keys=True))

    def start(self, profile: ProjectProfile, *, confirmed: bool, task_text: str = "", cancelled=lambda: False):
        # Clone the mutable nested configuration and persist canonical root.
        profile = ProjectProfile.model_validate(profile.model_dump())
        origin, common = self.manager._origin(Path(profile.project.root))
        raw = profile.model_dump()
        raw["project"]["root"] = str(origin)
        profile = ProjectProfile.model_validate(raw)
        session_id = uuid.uuid4().hex
        approval = approve_local(profile, session_id, confirmed=confirmed)
        base = self.manager.git.head(origin)
        token = uuid.uuid4().hex
        initial = RunState(
            schema_version=1, session_id=session_id, task_id=uuid.uuid4().hex,
            project_id=hashlib.sha256(os.fsencode(common)).hexdigest()[:32],
            state="INITIALIZED", iteration=0, consecutive_failures=0,
            original_commit=base, last_accepted_commit=base, candidate_commit=None,
            worktree_id=token, profile_digest=profile_digest(profile),
            pending_operation_id=None, revision=0, updated_at=utc_now(), stop_reason=None,
        )
        with self._exclusive(session_id):
            state = self.store.create(initial, profile, task_text=task_text)
            try:
                state = self._move(state, "COLLECTING_CONTEXT", "workspace_intent", operation=True)
                workspace = self.manager.create(origin, token=token, expected_commit=base)
                state = self._move(state, "VERIFYING", "baseline_intent", operation=True)
                outcome = self.verifier.verify(workspace, state, profile, approval,
                                               staged=False, cancelled=cancelled)
                self._evidence(state, profile, outcome)
                if not outcome.cleanup_confirmed or not outcome.candidate_intact:
                    raise RecoveryRequired("Baseline cleanup or integrity uncertain")
                if outcome.verified_tree is None:
                    state = self._move(state, "FAILED", "baseline_failed",
                                       stop_reason="Baseline verification did not pass")
                else:
                    state = self._move(state, "WAITING_FOR_PROVIDER", "baseline_passed")
            except BaseException:
                self._recover(session_id)
                raise
        return state

    def approve(self, session_id: str, *, confirmed: bool) -> LocalApproval:
        return approve_local(self.store.get_profile(session_id), session_id, confirmed=confirmed)

    def _report(self, state, profile, envelope, *, digest=None, applied="not_run",
                verified="not_run", rollback="not_needed", checks=(), paths=(),
                commit=None, error="", success=False):
        failures = 0 if success else state.consecutive_failures + 1
        complete = success and envelope.decision == "DONE"
        limited = (state.iteration >= profile.execution.max_iterations or
                   failures >= profile.execution.max_consecutive_failures)
        action = ("review_complete" if complete else "stop" if limited else
                  "request_next" if success else "request_fix")
        report = VerificationReport(
            schema_version=1, session_id=state.session_id, task_id=state.task_id,
            iteration=state.iteration, base_commit=envelope.base_commit,
            candidate_digest=digest, resulting_commit=commit,
            apply_status=applied, verification_status=verified, rollback_status=rollback,
            changed_files=list(paths), checks=list(checks), next_action=action,
            error_summary=error,
        )
        state = self._move(state, "REPORTING", "iteration_report", report=report,
                           last_accepted_commit=commit or state.last_accepted_commit,
                           consecutive_failures=failures, stop_reason=None)
        return self._finish_report(state, report), report

    def _finish_report(self, state, report):
        target = {"review_complete": "COMPLETED", "stop": "FAILED",
                  "request_next": "WAITING_FOR_PROVIDER", "request_fix": "WAITING_FOR_PROVIDER"}[report.next_action]
        reason = "Iteration or failure limit reached" if target == "FAILED" else None
        return self._move(state, target, "report_finalized", stop_reason=reason)

    def submit(self, session_id: str, envelope: PatchEnvelope, data: bytes | None,
               approval: LocalApproval, *, cancelled=lambda: False, expected_revision: int | None = None):
        envelope = PatchEnvelope.model_validate(envelope.model_dump())
        with self._exclusive(session_id):
            state = self.store.get(session_id)
            profile = self.store.get_profile(session_id)
            from .codex_provider import assert_provider_idle
            assert_provider_idle(self.store, session_id)
            if expected_revision is not None and state.revision != expected_revision:
                raise ValueError("Session revision changed before submission")
            if state.state != "WAITING_FOR_PROVIDER" or state.pending_operation_id:
                raise ValueError("Session not waiting for provider")
            if (envelope.session_id != state.session_id or envelope.task_id != state.task_id
                    or envelope.iteration != state.iteration + 1
                    or envelope.base_commit != state.last_accepted_commit
                    or envelope.iteration > profile.execution.max_iterations):
                raise ValueError("Provider response is stale or mismatched")
            if (envelope.artifact_type == "none") != (data is None):
                raise ValueError("Artifact payload mismatch")
            if self._expired(state, profile):
                self._move(state, "FAILED", "provider_wait_expired", stop_reason="Provider wait expired")
                raise ValueError("Provider wait expired")
            workspace = self._assert_clean_or_recover(state, profile)
            self.verifier._check_approval(profile, state, approval, workspace)
            if cancelled():
                raise ExecutionBlocked("Cancelled before patch operation")
            state = self._move(state, "VALIDATING_PATCH", "response_received",
                               iteration=envelope.iteration)
            try:
                receipt = None
                if data is not None:
                    try:
                        receipt = self.artifacts.receive(envelope, data, profile.execution.max_patch_bytes)
                    except (ValueError, ArtifactConflict):
                        return self._report(state, profile, envelope, applied="fail",
                                            error="Invalid or duplicate artifact")
                    state = self._move(state, "CHECKPOINT_CREATED", "base_confirmed")
                    state = self._move(state, "APPLYING", "apply_intent", operation=True)
                    try:
                        receipt = self.patch.apply(workspace, state, profile)
                    except (ValueError, GitError):
                        current = self.artifacts.get(session_id, state.iteration)
                        if (current.status not in {"received", "rejected"}
                                or self.manager.git.head(workspace.path) != state.last_accepted_commit
                                or not self.manager.git.clean(workspace.path, include_ignored=True)):
                            raise RecoveryRequired("Patch rejection is not clean")
                        if current.status == "received":
                            self.artifacts.transition(session_id, state.iteration, "received",
                                                      "rejected", state.pending_operation_id)
                        return self._report(state, profile, envelope, digest=current.digest,
                                            applied="fail", error="Patch validation or apply check failed")
                state = self._move(state, "VERIFYING", "verification_intent", operation=True)
                outcome = self.verifier.verify(workspace, state, profile, approval,
                                               staged=receipt is not None, cancelled=cancelled)
                self._evidence(state, profile, outcome)
                if not outcome.cleanup_confirmed or not outcome.candidate_intact:
                    raise RecoveryRequired("Verification cleanup or integrity uncertain")
                digest = receipt.digest if receipt else None
                paths = receipt.envelope.expected_files if receipt else []
                applied = "pass" if receipt else "not_run"
                if outcome.verified_tree is None:
                    rollback = "not_needed"
                    if receipt:
                        state = self._move(state, "ROLLING_BACK", "rollback_intent", operation=True)
                        self.patch.rollback(workspace, state, profile)
                        rollback = "pass"
                    return self._report(state, profile, envelope, digest=digest, applied=applied,
                                        verified=outcome.status, rollback=rollback,
                                        checks=outcome.checks, paths=paths,
                                        error="Verification did not pass")
                commit = state.last_accepted_commit
                if receipt:
                    state = self._move(state, "ACCEPTING", "checkpoint_intent", operation=True)
                    commit = self.patch.accept(workspace, state, profile,
                                               verified_tree=outcome.verified_tree,
                                               before_ref_update=lambda commit, tree:
                                               self.store.record_checkpoint_plan(state, commit, tree))
                return self._report(state, profile, envelope, digest=digest, applied=applied,
                                    verified="pass", checks=outcome.checks, paths=paths,
                                    commit=commit, success=True)
            except BaseException:
                self._recover(session_id)
                raise

    def cancel_waiting(self, session_id):
        with self._exclusive(session_id):
            state = self.store.get(session_id)
            if state.state not in {"WAITING_FOR_PROVIDER", "PAUSED"}:
                raise ValueError("Only a waiting or paused session may be cancelled here")
            return self._move(state, "CANCELLED", "local_cancel", stop_reason="Cancelled locally")

    @staticmethod
    def _expired(state, profile):
        updated = datetime.fromisoformat(state.updated_at)
        if updated.tzinfo is None:
            raise RecoveryRequired("Invalid waiting timestamp")
        age = (datetime.now(timezone.utc) - updated).total_seconds()
        return age >= profile.execution.provider_timeout_seconds

    def _assert_clean_or_recover(self, state, profile):
        try:
            workspace = self._workspace(state, profile)
            if (self.manager.git.head(workspace.path) != state.last_accepted_commit
                    or not self.manager.git.clean(workspace.path, include_ignored=True)):
                raise RecoveryRequired("Managed workspace differs from accepted checkpoint")
            return workspace
        except Exception:
            self._recover(state.session_id)
            raise

    def pause(self, session_id):
        with self._exclusive(session_id):
            state = self.store.get(session_id)
            if state.state != "WAITING_FOR_PROVIDER":
                raise ValueError("Only waiting sessions may be paused")
            profile = self.store.get_profile(session_id)
            if self._expired(state, profile):
                return self._move(state, "FAILED", "provider_wait_expired",
                                  stop_reason="Provider wait expired")
            self._assert_clean_or_recover(state, profile)
            return self._move(state, "PAUSED", "local_pause")

    def resume(self, session_id):
        with self._exclusive(session_id):
            state = self.store.get(session_id)
            profile = self.store.get_profile(session_id)
            if state.state == "PAUSED":
                self._assert_clean_or_recover(state, profile)
                return self._move(state, "WAITING_FOR_PROVIDER", "local_resume")
            if state.state == "WAITING_FOR_PROVIDER":
                if self._expired(state, profile):
                    return self._move(state, "FAILED", "provider_wait_expired",
                                      stop_reason="Provider wait expired")
                self._assert_clean_or_recover(state, profile)
                return state
            if state.state == "REPORTING" and state.pending_operation_id is None:
                # The report and accepted HEAD were persisted atomically. Only
                # finalize this already completed operation; never replay Git.
                self._assert_clean_or_recover(state, profile)
                return self._finish_report(state, self.store.get_report(session_id, state.iteration))
            if state.state in _ACTIVE:
                self._recover(session_id)
                return self.store.get(session_id)
            raise ValueError("Session is not resumable")

    def reconcile(self, session_id, *, confirmed: bool, expected_revision=None):
        """Explicit evidence-only recovery; never replay external operations."""
        if confirmed is not True:
            raise ValueError("Confirm all interrupted processes have stopped before reconciliation")
        from .recovery import reconcile_checkpoint
        with self._exclusive(session_id):
            from .codex_provider import assert_provider_idle
            assert_provider_idle(self.store, session_id)
            if expected_revision is not None and self.store.get(session_id).revision != expected_revision:
                raise StateConflict("Recovery revision changed; inspect again")
            return reconcile_checkpoint(self, session_id)

    def release(self, session_id, *, confirmed: bool):
        if confirmed is not True:
            raise ValueError("Explicit release confirmation required")
        from .recovery import release_workspace
        with self._exclusive(session_id):
            from .codex_provider import assert_provider_idle
            assert_provider_idle(self.store, session_id)
            return release_workspace(self, session_id)

    def inspect(self, session_id):
        # Inspection is read-only. A busy session is not mistaken for a crash.
        with self._exclusive(session_id):
            state = self.store.get(session_id)
            receipt = None
            if state.iteration:
                try:
                    r = self.artifacts.get(session_id, state.iteration)
                    receipt = {"digest": r.digest, "status": r.status, "tree": r.tree,
                               "operation_id": r.operation}
                except KeyError:
                    pass
            return {
                "state": state.model_dump(mode="json"),
                "expected_worktree": str(self.manager.worktrees / state.worktree_id),
                "expected_branch": "automation/" + state.worktree_id,
                "receipt": receipt,
                "release": self.store.get_release(session_id),
                "events": self.store.history(session_id, limit=1000),
                "recovery_note": "Inspection does not prove process exit or external side-effect cleanup.",
            }
