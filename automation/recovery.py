"""Evidence-only reconciliation. No reset, apply, command rerun or ref update."""
from pathlib import Path
import re

from .contracts import VerificationCheck
from .patch_engine import RecoveryRequired
from .paths import reject_redirect
from .workspace import WorkspaceError


def _require(condition, message):
    if not condition:
        raise RecoveryRequired(message)


def _same_binding(a, b):
    return all(getattr(a, field) == getattr(b, field) for field in (
        "session_id", "task_id", "project_id", "iteration", "profile_digest",
        "original_commit", "last_accepted_commit", "worktree_id", "consecutive_failures"))


def _verification(engine, intent, profile, receipt):
    verify = engine.store.event_state(intent.session_id, intent.revision - 1)
    _require(verify.state == "VERIFYING" and _same_binding(verify, intent),
             "Verification event does not precede operation")
    evidence = engine.store.get_evidence(verify)
    _require(evidence.get("session_id") == intent.session_id
             and evidence.get("iteration") == intent.iteration
             and evidence.get("operation_id") == verify.pending_operation_id
             and evidence.get("profile_digest") == intent.profile_digest
             and evidence.get("tree") == receipt.tree
             and evidence.get("cleanup_confirmed") is True
             and evidence.get("candidate_intact") is True,
             "Verification evidence does not bind to candidate")
    checks = [VerificationCheck.model_validate(c) for c in evidence["checks"]]
    names = [c.name for c in checks]
    _require(len(names) == len(set(names)) and names == [
        c.name for c in profile.verification.commands[:len(names)]
    ], "Unexpected verification check sequence")
    status = evidence.get("status")
    if status == "pass":
        _require(len(checks) == len(profile.verification.commands)
                 and all(not configured.required or check.status == "pass"
                         for configured, check in zip(profile.verification.commands, checks))
                 and not any(c.status in {"blocked", "timeout", "cancelled"} for c in checks),
                 "Passing evidence is incomplete")
    return status, checks


def reconcile_checkpoint(engine, session_id):
    state = engine.store.get(session_id)
    profile = engine.store.get_profile(session_id)
    if state.state == "RECOVERY_REQUIRED":
        intent = engine.store.event_state(session_id, state.revision - 1)
        _require(_same_binding(state, intent)
                 and state.pending_operation_id == intent.pending_operation_id,
                 "Interrupted state does not match its event")
    else:
        intent = state
    _require(intent.state in {"ACCEPTING", "ROLLING_BACK", "REPORTING"},
             "No supported evidence-only recovery for this operation")
    workspace = engine._workspace(state, profile)
    git = engine.manager.git
    head = git.head(workspace.path)
    _require(git.clean(workspace.path, include_ignored=True), "Workspace is not clean")
    if intent.state == "REPORTING":
        _require(state.pending_operation_id is None and head == state.last_accepted_commit,
                 "Report checkpoint mismatch")
        report = engine.store.get_report(session_id, state.iteration)
        _require(report.task_id == state.task_id
                 and (report.resulting_commit or report.base_commit) == head,
                 "Persisted report does not match checkpoint")
        if state.state == "RECOVERY_REQUIRED":
            state = engine._move(state, "REPORTING", "reconcile_existing_report", stop_reason=None)
        return engine._finish_report(state, report)

    _require(intent.iteration > 0 and bool(intent.pending_operation_id), "Missing operation intent")
    receipt = engine.artifacts.get(session_id, intent.iteration)
    envelope = receipt.envelope
    _require(envelope.task_id == intent.task_id and envelope.base_commit == intent.last_accepted_commit
             and receipt.operation == intent.pending_operation_id and bool(receipt.tree),
             "Patch receipt is not bound to interrupted operation")
    status, checks = _verification(engine, intent, profile, receipt)
    if intent.state == "ACCEPTING":
        _require(receipt.status in {"accepting", "accepted"} and status == "pass",
                 "Checkpoint lacks successful verification or acceptance intent")
        plan = engine.store.get_checkpoint_plan(intent)
        _require(head == plan["commit_sha"] and receipt.tree == plan["tree_sha"],
                 "HEAD is not the exact planned checkpoint")
        _require(git.line(workspace.path, "rev-parse", "HEAD^{tree}") == receipt.tree
                 and git.line(workspace.path, "rev-list", "--parents", "-n", "1", "HEAD").split()
                 == [head, intent.last_accepted_commit],
                 "Checkpoint tree or parent mismatch")
        engine.manager._validate_tree(workspace.path, head)
        if receipt.status == "accepting":
            engine.artifacts.transition(session_id, state.iteration, "accepting", "accepted",
                                        intent.pending_operation_id, receipt.tree)
        final, _ = engine._report(state, profile, envelope, digest=receipt.digest, applied="pass",
                                  verified="pass", checks=checks, paths=envelope.expected_files,
                                  commit=head, success=True)
    else:
        _require(receipt.status in {"rolling_back", "rolled_back"}
                 and status in {"fail", "blocked"} and head == intent.last_accepted_commit,
                 "Rollback or verification outcome is not proven")
        if receipt.status == "rolling_back":
            engine.artifacts.transition(session_id, state.iteration, "rolling_back", "rolled_back",
                                        intent.pending_operation_id)
        final, _ = engine._report(state, profile, envelope, digest=receipt.digest, applied="pass",
                                  verified=status, rollback="pass", checks=checks,
                                  paths=envelope.expected_files, error="Verification did not pass")
    return final


def release_workspace(engine, session_id):
    state = engine.store.get(session_id)
    _require(state.state in {"COMPLETED", "FAILED", "CANCELLED"} and not state.pending_operation_id,
             "Only terminal sessions may be released")
    profile = engine.store.get_profile(session_id)
    token = state.worktree_id
    _require(bool(re.fullmatch(r"[0-9a-f]{32}", token)), "Invalid worktree identity")
    branch = "automation/" + token
    receipt = engine.store.get_release(session_id)
    if receipt:
        _require(receipt["revision"] == state.revision and receipt["branch"] == branch
                 and receipt["commit_sha"] == state.last_accepted_commit,
                 "Release receipt does not match session")
        if receipt["status"] == "completed":
            # Idempotence is not evidence that the retained branch still exists.
            from .checkpoint_view import accepted_checkpoint
            from .store import TERMINAL
            accepted_checkpoint(engine, state, profile, allowed_states=TERMINAL)
            return branch
        _require(receipt["status"] == "started", "Unknown release outcome")
    if not receipt:
        workspace = engine._workspace(state, profile)
        _require(engine.manager.git.head(workspace.path) == state.last_accepted_commit
                 and engine.manager.git.clean(workspace.path, include_ignored=True),
                 "Release requires a clean accepted checkpoint")
        engine.store.begin_release(state, branch)
        engine.manager.release_clean(workspace)

    # With an existing intent, only recognize an already removed worktree.
    # Do not retry worktree removal if Git metadata or the directory remains.
    origin, common = engine.manager._origin(Path(profile.project.root))
    path = engine.manager.worktrees / token
    metadata = common / "worktrees" / token
    for candidate in (path, metadata):
        reject_redirect(candidate)
        _require(not candidate.exists(), "Release interrupted; worktree or metadata remains")
    _require(engine.manager.git.line(origin, "rev-parse", "--verify",
                                     "refs/heads/" + branch + "^{commit}") == state.last_accepted_commit,
             "Retained branch checkpoint mismatch")
    lock = engine.manager._lock_path(common)
    reject_redirect(lock)
    if lock.exists():
        # Only remove our own lock once both Git removal effects are proven.
        engine.manager._release(common, token)
    engine.store.finish_release(state, branch)
    return branch
