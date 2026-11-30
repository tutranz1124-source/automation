"""Read-only IDE handoff. Never launch an editor or construct shell commands."""
from .checkpoint_view import accepted_checkpoint
from .store import TERMINAL

_VIEWABLE = TERMINAL | {"WAITING_FOR_PROVIDER", "PAUSED"}


def workspace_location(engine, session_id):
    with engine._exclusive(session_id):
        state = engine.store.get(session_id)
        profile = engine.store.get_profile(session_id)
        view = accepted_checkpoint(engine, state, profile, allowed_states=_VIEWABLE)
        return {"session_id": session_id, "revision": state.revision,
                "profile_digest": state.profile_digest, "branch": view.branch,
                "accepted_commit": state.last_accepted_commit,
                "origin_path": str(view.origin),
                "worktree_path": None if view.worktree is None else str(view.worktree),
                "released": view.worktree is None}
