"""Export a terminal session's accepted net textual diff without mutating either workspace."""
import hashlib
import os
from pathlib import Path
import re

from .codex_provider import assert_provider_idle
from .patch_engine import RecoveryRequired
from .patches import parse_patch, validate_scope
from .store import TERMINAL

MAX_HANDOFF_BYTES = 16 * 1024 * 1024


def export_handoff(engine, session_id):
    with engine._exclusive(session_id):
        state = engine.store.get(session_id)
        profile = engine.store.get_profile(session_id)
        assert_provider_idle(engine.store, session_id)
        if state.state not in TERMINAL or state.pending_operation_id:
            raise ValueError("Only a terminal session can export its accepted changes")
        token = state.worktree_id
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            raise RecoveryRequired("Invalid worktree identity")
        origin, common = engine.manager._origin(Path(profile.project.root))
        if hashlib.sha256(os.fsencode(common)).hexdigest()[:32] != state.project_id:
            raise RecoveryRequired("Repository identity mismatch")
        branch = "automation/" + token
        receipt = engine.store.get_release(session_id)
        git = engine.manager.git
        if receipt is not None:
            if (receipt["status"] != "completed" or receipt["revision"] != state.revision
                    or receipt["branch"] != branch or receipt["commit_sha"] != state.last_accepted_commit):
                raise RecoveryRequired("Release evidence mismatch")
        else:
            workspace = engine._workspace(state, profile)
            if (git.head(workspace.path) != state.last_accepted_commit
                    or not git.clean(workspace.path, include_ignored=True)):
                raise RecoveryRequired("Managed checkpoint is not clean")
        ref = "refs/heads/" + branch + "^{commit}"
        if git.line(origin, "rev-parse", "--verify", ref) != state.last_accepted_commit:
            raise RecoveryRequired("Accepted branch no longer matches session")
        git.run(origin, "merge-base", "--is-ancestor", state.original_commit, state.last_accepted_commit)
        # Do not diff the current index or working tree. Explicitly disable external
        # diff drivers and text conversion; unsupported net changes fail closed.
        data = git.run(origin, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                       "--no-color", "--no-relative", "--ignore-submodules=none",
                       "--src-prefix=a/", "--dst-prefix=b/", "--full-index",
                       state.original_commit, state.last_accepted_commit, "--")
        changes = parse_patch(data, MAX_HANDOFF_BYTES) if data else ()
        for change in changes:
            validate_scope(change.path, profile.project.allowed_paths, profile.security.protected_paths)
        # Do not present partial or stale export when the retained ref has moved.
        if git.line(origin, "rev-parse", "--verify", ref) != state.last_accepted_commit:
            raise RecoveryRequired("Accepted branch changed during export")
        return {"session_id": session_id, "revision": state.revision, "profile_digest": state.profile_digest,
                "state": state.state, "branch": branch, "base_commit": state.original_commit,
                "accepted_commit": state.last_accepted_commit, "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "files": [{"path": c.path, "kind": c.kind} for c in changes],
                "patch": data.decode("utf-8", errors="strict")}
