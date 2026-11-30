"""Read-only offline inventory of the recovery scope, not a backup operation."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from .checkpoint_view import accepted_checkpoint
from .contracts import RunState
from .git import Git
from .orchestrator import Orchestrator
from .paths import reject_redirect
from .store import StateStore
from .update_readiness import (MAX_SESSIONS, QUIESCENT, fingerprint,
                               inspect_update, offline_database)
from .workspace import WorkspaceManager

DATABASES = ("state.sqlite3", "artifacts/receipts.sqlite3", "logs/execution.sqlite3")


class SnapshotStore:
    """Adapter for checkpoint validation, sharing one immutable offline snapshot."""
    def __init__(self, db):
        self.db = db

    @contextmanager
    def connection(self):
        yield self.db

    def get_release(self, session_id):
        row = self.db.execute("""SELECT revision,branch,commit_sha,status
            FROM workspace_releases WHERE session_id=?""", (session_id,)).fetchone()
        return dict(row) if row else None


def inspect_backup(root: Path, *, confirmed=False):
    result = {"plan_ready": False, "backup_created": False,
              "restore_verified": False, "process_quiescence_verified": False,
              "databases": [], "checkpoints": [], "blockers": [],
              "not_in_checkpoint_scope": ["inbox inputs", "scratch and interrupted evidence",
                  "uncommitted or ignored project files", "unrelated repository branches",
                  "provider credentials and application environment"]}
    blockers = result["blockers"]
    if confirmed is not True:
        blockers.append("Stop all runtime and target repository writers before confirming.")
        return result
    preflight = inspect_update(root, confirmed=True)
    if not preflight["metadata_ready"]:
        blockers.extend(preflight["blockers"])
        return result
    try:
        root = root.expanduser().absolute()
        state_path = root / DATABASES[0]
        if not state_path.is_file():
            blockers.append("No initialized state database to back up.")
            return result
        before = {}
        for name in DATABASES:
            path = root / name
            reject_redirect(path.parent)
            reject_redirect(path)
            if path.exists():
                before[name] = fingerprint(path)
                result["databases"].append({"path": name, "bytes": before[name][2]})
        with offline_database(state_path) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT session_id,revision,state_json,profile_json
                FROM sessions ORDER BY session_id LIMIT ?""", (MAX_SESSIONS + 1,)).fetchall()
            if len(rows) > MAX_SESSIONS:
                blockers.append("Session inspection limit exceeded.")
                return result
            if db.execute("SELECT 1 FROM verification_evidence LIMIT 1").fetchone() and DATABASES[2] not in before:
                blockers.append("Verification evidence exists but execution log database is missing.")
            if rows:
                manager = WorkspaceManager(Git(root / "empty-hooks"), root / "worktrees", runtime_root=root)
                engine = SimpleNamespace(store=SnapshotStore(db), manager=manager)
                engine._workspace = lambda state, profile: Orchestrator._workspace(engine, state, profile)
                for row in rows:
                    try:
                        state = RunState.model_validate_json(row["state_json"])
                        profile = StateStore._bound_profile(row, row["session_id"])
                        view = accepted_checkpoint(engine, state, profile, allowed_states=QUIESCENT)
                        if manager.git.line(view.origin, "rev-parse", "--is-shallow-repository") != "false":
                            raise ValueError("Shallow repository")
                        manager.git.run(view.origin, "merge-base", "--is-ancestor",
                                        state.original_commit, state.last_accepted_commit)
                        result["checkpoints"].append({
                            "session_id": state.session_id, "revision": state.revision,
                            "repository": str(view.origin), "branch": view.branch,
                            "original_commit": state.original_commit,
                            "accepted_commit": state.last_accepted_commit,
                            "worktree_released": view.worktree is None})
                    except (OSError, ValueError, RuntimeError, sqlite3.Error):
                        blockers.append("Checkpoint not verified for session " + row["session_id"])
                for item in result["checkpoints"]:
                    actual = manager.git.line(Path(item["repository"]), "rev-parse", "--verify",
                                              "refs/heads/" + item["branch"] + "^{commit}")
                    if actual != item["accepted_commit"]:
                        blockers.append("Accepted branch changed during inspection.")
        for name in DATABASES:
            path = root / name
            if name in before:
                if fingerprint(path) != before[name]:
                    blockers.append("Runtime database changed during inspection.")
            elif path.exists():
                blockers.append("Runtime database appeared during inspection.")
        result["plan_ready"] = not blockers
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        blockers.append("Backup scope could not be safely inspected; inspect locally.")
    return result
