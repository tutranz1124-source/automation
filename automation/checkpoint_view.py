"""Shared accepted-checkpoint validation for local read-only handoff operations.

Caller holds the session lock. This verifies local evidence, not a security sandbox.
"""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re

from .codex_provider import assert_provider_idle
from .patch_engine import RecoveryRequired
from .paths import reject_redirect
from .store import TERMINAL


@dataclass(frozen=True)
class CheckpointView:
    origin: Path
    branch: str
    worktree: Path | None

    def assert_ref(self, git, commit):
        if git.line(self.origin, "rev-parse", "--verify",
                    "refs/heads/" + self.branch + "^{commit}") != commit:
            raise RecoveryRequired("Accepted branch no longer matches session")


def accepted_checkpoint(engine, state, profile, *, allowed_states):
    assert_provider_idle(engine.store, state.session_id)
    if state.state not in allowed_states or state.pending_operation_id:
        raise ValueError("Session is not available for accepted-checkpoint review")
    token = state.worktree_id
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise RecoveryRequired("Invalid worktree identity")
    origin, common = engine.manager._origin(Path(profile.project.root))
    if hashlib.sha256(os.fsencode(common)).hexdigest()[:32] != state.project_id:
        raise RecoveryRequired("Repository identity mismatch")
    branch = "automation/" + token
    receipt = engine.store.get_release(state.session_id)
    path = None
    if receipt is not None:
        if (state.state not in TERMINAL or receipt["status"] != "completed"
                or receipt["revision"] != state.revision or receipt["branch"] != branch
                or receipt["commit_sha"] != state.last_accepted_commit):
            raise RecoveryRequired("Release evidence mismatch")
        for candidate in (engine.manager.worktrees / token, common / "worktrees" / token):
            reject_redirect(candidate)
            if candidate.exists():
                raise RecoveryRequired("Released worktree or metadata reappeared")
    else:
        workspace = engine._workspace(state, profile)
        git = engine.manager.git
        if (git.head(workspace.path) != state.last_accepted_commit
                or not git.clean(workspace.path, include_ignored=True)):
            raise RecoveryRequired("Managed workspace differs from accepted checkpoint")
        path = workspace.path
    view = CheckpointView(origin, branch, path)
    view.assert_ref(engine.manager.git, state.last_accepted_commit)
    return view
