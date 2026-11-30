"""Export a terminal session's accepted net textual diff without mutating either workspace."""
import hashlib
from .checkpoint_view import accepted_checkpoint
from .patches import parse_patch, validate_scope
from .store import TERMINAL

MAX_HANDOFF_BYTES = 16 * 1024 * 1024


def export_handoff(engine, session_id):
    with engine._exclusive(session_id):
        state = engine.store.get(session_id)
        profile = engine.store.get_profile(session_id)
        view = accepted_checkpoint(engine, state, profile, allowed_states=TERMINAL)
        git = engine.manager.git
        origin = view.origin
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
        view.assert_ref(git, state.last_accepted_commit)
        return {"session_id": session_id, "revision": state.revision, "profile_digest": state.profile_digest,
                "state": state.state, "branch": view.branch, "base_commit": state.original_commit,
                "accepted_commit": state.last_accepted_commit, "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "files": [{"path": c.path, "kind": c.kind} for c in changes],
                "patch": data.decode("utf-8", errors="strict")}
