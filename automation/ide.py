"""Read-only IDE handoff. Never launch an editor or construct shell commands."""
import hashlib
import os
from pathlib import Path
import re

from .codex_provider import assert_provider_idle
from .patch_engine import RecoveryRequired
from .store import TERMINAL

_VIEWABLE = TERMINAL | {"WAITING_FOR_PROVIDER", "PAUSED"}


def workspace_location(engine, session_id):
    with engine._exclusive(session_id):
        state = engine.store.get(session_id)
        profile = engine.store.get_profile(session_id)
        assert_provider_idle(engine.store, session_id)
        if state.state not in _VIEWABLE or state.pending_operation_id:
            raise ValueError("Workspace is not available for IDE review")
        token = state.worktree_id
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            raise RecoveryRequired("Invalid worktree identity")
        origin, common = engine.manager._origin(Path(profile.project.root))
        if hashlib.sha256(os.fsencode(common)).hexdigest()[:32] != state.project_id:
            raise RecoveryRequired("Repository identity mismatch")
        branch = "automation/" + token
        receipt = engine.store.get_release(session_id)
        path = None
        if receipt is not None:
            if (state.state not in TERMINAL or receipt["status"] != "completed"
                    or receipt["revision"] != state.revision or receipt["branch"] != branch
                    or receipt["commit_sha"] != state.last_accepted_commit):
                raise RecoveryRequired("Release evidence mismatch")
        else:
            workspace = engine._workspace(state, profile)
            if (engine.manager.git.head(workspace.path) != state.last_accepted_commit
                    or not engine.manager.git.clean(workspace.path, include_ignored=True)):
                raise RecoveryRequired("Managed workspace differs from accepted checkpoint")
            path = str(workspace.path)
        if engine.manager.git.line(origin, "rev-parse", "--verify",
                                  "refs/heads/" + branch + "^{commit}") != state.last_accepted_commit:
            raise RecoveryRequired("Accepted branch mismatch")
        return {"session_id": session_id, "revision": state.revision,
                "profile_digest": state.profile_digest, "branch": branch,
                "accepted_commit": state.last_accepted_commit,
                "origin_path": str(origin), "worktree_path": path,
                "released": receipt is not None}
