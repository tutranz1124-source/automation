"""Staging and checkpoint primitives. P4 must persist operation intent first."""
from .artifacts import ArtifactStore
from .config import profile_digest
from .contracts import ProjectProfile, RunState
from .git import GitError
from .patches import parse_patch, validate_changes
from .paths import safe_target
from .workspace import ManagedWorkspace, WorkspaceManager


class RecoveryRequired(RuntimeError):
    """Do not retry or release the worktree before reconciliation."""


class PatchEngine:
    def __init__(self, manager: WorkspaceManager, artifacts: ArtifactStore):
        self.manager = manager
        self.git = manager.git
        self.artifacts = artifacts

    def _bind(self, workspace, state, profile, expected_state):
        self.manager.assert_owned(workspace)
        if (state.state != expected_state or not state.pending_operation_id
                or state.worktree_id != workspace.lock_token
                or state.original_commit != workspace.original_commit
                or state.profile_digest != profile_digest(profile)
                or state.iteration < 1 or state.iteration > profile.execution.max_iterations):
            raise ValueError("Operation is not bound to the current session")
        from pathlib import Path
        if Path(profile.project.root).resolve(strict=True) != workspace.origin:
            raise ValueError("Profile origin mismatch")
        receipt = self.artifacts.get(state.session_id, state.iteration)
        if (receipt.envelope.task_id != state.task_id
                or receipt.envelope.base_commit != state.last_accepted_commit
                or self.git.head(workspace.path) != state.last_accepted_commit):
            raise ValueError("Stale or mismatched base commit")
        return receipt

    def _transition(self, state, expected, new, tree=None):
        return self.artifacts.transition(state.session_id, state.iteration, expected,
                                         new, state.pending_operation_id, tree)

    def _staged(self, path):
        try:
            self.git.assert_visible_index(path)
        except GitError as exc:
            raise RecoveryRequired("Candidate index visibility cannot be verified") from exc
        raw = self.git.run(path, "diff", "--cached", "--name-status", "-z",
                           "--no-renames", "--no-ext-diff", "--no-textconv")
        entries = raw.decode("utf-8", errors="strict").split("\0")[:-1]
        if len(entries) % 2:
            raise RecoveryRequired("Unexpected staged diff format")
        pairs = list(zip(entries[::2], entries[1::2]))
        if any(kind not in {"A", "M", "D"} for kind, _ in pairs):
            raise RecoveryRequired("Unsupported staged changes")
        # No unexpected unstaged changes, untracked files or ignored files.
        if (self.git.run(path, "diff", "--name-only", "-z", "--no-ext-diff", "--no-textconv")
                or self.git.run(path, "ls-files", "--others", "-z")):
            raise RecoveryRequired("Unexpected working directory changes")
        return set(pairs)

    def _candidate(self, workspace, receipt, max_bytes):
        changes = parse_patch(receipt.data, max_bytes)
        expected = {(c.kind, c.path) for c in changes}
        for change in changes:
            target = safe_target(workspace.path, change.path)
            if target.exists() != (change.kind != "D"):
                raise RecoveryRequired("Candidate target existence mismatch")
        if self._staged(workspace.path) != expected:
            raise RecoveryRequired("Staged changes differ from validated patch")
        tree = self.git.line(workspace.path, "write-tree")
        self.manager._validate_tree(workspace.path, tree)
        # Check actual raw diff for mode changes, even if status is M.
        raw = self.git.run(workspace.path, "diff", "--cached", "--raw", "-z", "--no-renames")
        fields = raw.split(b"\0")[:-1]
        if len(fields) != len(expected) * 2:
            raise RecoveryRequired("Unexpected raw diff")
        for meta in fields[::2]:
            old, new = meta.split()[:2]
            old = old.removeprefix(b":")
            if (old not in {b"000000", b"100644", b"100755"}
                    or new not in {b"000000", b"100644", b"100755"}
                    or (old != b"000000" and new != b"000000" and old != new)):
                raise RecoveryRequired("Unexpected file mode change")
        return tree

    def apply(self, workspace: ManagedWorkspace, state: RunState, profile: ProjectProfile):
        receipt = self._bind(workspace, state, profile, "APPLYING")
        if receipt.status != "received":
            raise RecoveryRequired("Patch already processed or in progress")
        if not self.git.clean(workspace.path, include_ignored=True):
            raise RecoveryRequired("Managed worktree must be clean")
        changes = parse_patch(receipt.data, profile.execution.max_patch_bytes)
        if {c.path for c in changes} != set(receipt.envelope.expected_files):
            raise ValueError("Actual and declared paths differ")
        validate_changes(workspace.path, changes, profile.project.allowed_paths,
                         profile.security.protected_paths)
        try:
            self.git.run(workspace.path, "apply", "--index", "--check", "--whitespace=error", "-",
                         data=receipt.data)
        except GitError:
            self._transition(state, "received", "rejected")
            raise
        self._transition(state, "received", "applying")
        try:
            self.git.run(workspace.path, "apply", "--index", "--whitespace=error", "-", data=receipt.data)
            tree = self._candidate(workspace, receipt, profile.execution.max_patch_bytes)
            return self._transition(state, "applying", "staged", tree)
        except Exception as exc:
            # Preserve evidence: never reset ambiguous partial mutations automatically.
            raise RecoveryRequired("Apply or post-apply validation failed") from exc

    def rollback(self, workspace, state, profile):
        receipt = self._bind(workspace, state, profile, "ROLLING_BACK")
        if receipt.status != "staged" or self._candidate(workspace, receipt, profile.execution.max_patch_bytes) != receipt.tree:
            raise RecoveryRequired("Rollback candidate cannot be verified")
        self._transition(state, "staged", "rolling_back")
        try:
            paths = [c.path for c in parse_patch(receipt.data, profile.execution.max_patch_bytes)]
            self.git.run(workspace.path, "restore", "--source=" + state.last_accepted_commit,
                         "--staged", "--worktree", "--", *paths)
            if self.git.head(workspace.path) != state.last_accepted_commit or not self.git.clean(workspace.path, include_ignored=True):
                raise RecoveryRequired("Rollback verification failed")
            return self._transition(state, "rolling_back", "rolled_back")
        except Exception as exc:
            raise RecoveryRequired("Rollback interrupted or failed") from exc

    def accept(self, workspace, state, profile, *, verified_tree: str,
               before_ref_update=lambda commit, tree: None):
        """Caller must supply independently verified tree; P4 owns verification gate."""
        receipt = self._bind(workspace, state, profile, "ACCEPTING")
        if (receipt.status != "staged" or receipt.tree != verified_tree
                or self._candidate(workspace, receipt, profile.execution.max_patch_bytes) != verified_tree):
            raise RecoveryRequired("Verified candidate does not match actual staged tree")
        self._transition(state, "staged", "accepting")
        try:
            commit = self.git.line(workspace.path, "-c", "user.name=Local AI Orchestrator",
                                   "-c", "user.email=automation@localhost.invalid",
                                   "commit-tree", verified_tree, "-p", state.last_accepted_commit,
                                   "-m", "Automation checkpoint")
            before_ref_update(commit, verified_tree)
            self.git.run(workspace.path, "update-ref", "refs/heads/" + workspace.branch,
                         commit, state.last_accepted_commit)
            if self.git.head(workspace.path) != commit or not self.git.clean(workspace.path, include_ignored=True):
                raise RecoveryRequired("Checkpoint verification failed")
            self._transition(state, "accepting", "accepted", verified_tree)
            return commit
        except Exception as exc:
            raise RecoveryRequired("Checkpoint interrupted or failed") from exc
