"""Offline update preflight. Never initialize, migrate, repair or modify runtime files."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
from .contracts import RunState
from .paths import reject_redirect, validate_db_path
from .store import SCHEMA_VERSION, TERMINAL

MAX_SESSIONS = 10000
QUIESCENT = TERMINAL | {"PAUSED"}
SIDECARS = ("-journal", "-wal", "-shm")


def fingerprint(path):
    validate_db_path(path)
    if any(path.with_name(path.name + suffix).exists() for suffix in SIDECARS):
        raise ValueError("SQLite sidecars require offline inspection")
    info = path.stat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@contextmanager
def offline_database(path):
    # Immutable is safe only for a fully stopped runtime with no sidecars.
    # It avoids creating or touching journal/shm files even on read.
    before = fingerprint(path)
    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        db.execute("PRAGMA query_only=ON")
        yield db
    finally:
        db.close()
    if fingerprint(path) != before:
        raise ValueError("Database changed during inspection")


def table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (name,)).fetchone() is not None


def inspect_update(root: Path, *, confirmed=False):
    result = {"metadata_ready": False, "schema_version": None,
              "supported_schema": SCHEMA_VERSION, "session_counts": {},
              "blockers": [], "process_quiescence_verified": False,
              "backup_verified": False, "migration_performed": False}
    blockers = result["blockers"]
    if confirmed is not True:
        blockers.append("Stop all orchestrator, provider and runner processes, then confirm.")
        return result
    try:
        root = root.expanduser().absolute()
        reject_redirect(root)
        if root.resolve() != root:
            raise ValueError("Runtime root must be canonical")
        if not root.exists():
            result["metadata_ready"] = True
            return result
        if not root.is_dir():
            raise ValueError("Runtime is not a directory")
        state_path = root / "state.sqlite3"
        reject_redirect(state_path)
        if not state_path.exists():
            if next(root.iterdir(), None) is not None:
                blockers.append("Nonempty runtime has no state database; inspect before updating.")
            else:
                result["metadata_ready"] = True
            return result

        with offline_database(state_path) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            result["schema_version"] = version
            if version != SCHEMA_VERSION:
                blockers.append("Database schema differs; back up and review migration compatibility.")
                return result
            if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                blockers.append("State database integrity check failed.")
                return result
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                blockers.append("State database contains broken foreign keys.")
                return result
            for index, (sid, revision, raw) in enumerate(db.execute(
                    "SELECT session_id,revision,state_json FROM sessions LIMIT ?",
                    (MAX_SESSIONS + 1,))):
                if index == MAX_SESSIONS:
                    blockers.append("Session inspection limit exceeded.")
                    break
                state = RunState.model_validate_json(raw)
                if state.session_id != sid or state.revision != revision:
                    raise ValueError("State identity mismatch")
                counts = result["session_counts"]
                counts[state.state] = counts.get(state.state, 0) + 1
                if state.state not in QUIESCENT or state.pending_operation_id or state.candidate_commit:
                    if "Sessions need pause, completion or recovery." not in blockers:
                        blockers.append("Sessions need pause, completion or recovery.")
            if db.execute("SELECT 1 FROM workspace_releases WHERE status IS NOT 'completed' LIMIT 1").fetchone():
                blockers.append("Incomplete worktree release requires inspection.")
            if table(db, "provider_attempts_v1") and db.execute(
                    "SELECT 1 FROM provider_attempts_v1 WHERE status IS NULL OR status NOT IN ('stopped','submitted') LIMIT 1").fetchone():
                blockers.append("Unresolved provider attempt requires inspection.")
            if table(db, "provider_probe_v1") and db.execute(
                    "SELECT 1 FROM provider_probe_v1 LIMIT 1").fetchone():
                blockers.append("Unresolved provider compatibility probe requires inspection.")
        for path, name in ((root / "artifacts" / "receipts.sqlite3", "patch_receipts_v1"),
                           (root / "logs" / "execution.sqlite3", "execution_logs_v1")):
            reject_redirect(path.parent)
            reject_redirect(path)
            if not path.exists():
                if name == "patch_receipts_v1" and result["session_counts"]:
                    blockers.append("Session history exists but artifact database is missing.")
                continue
            with offline_database(path) as db:
                if not table(db, name) or db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                    blockers.append("Artifact or log database integrity check failed.")
                elif name == "patch_receipts_v1" and db.execute(
                        "SELECT 1 FROM patch_receipts_v1 WHERE status IS NULL OR status NOT IN ('accepted','rolled_back','rejected') LIMIT 1").fetchone():
                    blockers.append("Incomplete patch receipt requires inspection.")
                elif name == "execution_logs_v1" and db.execute(
                        "SELECT 1 FROM execution_logs_v1 WHERE cleanup_confirmed IS NOT 1 LIMIT 1").fetchone():
                    blockers.append("Execution cleanup not confirmed in historical logs.")
        result["metadata_ready"] = not blockers
    except (OSError, ValueError, sqlite3.Error):
        blockers.append("Runtime metadata could not be safely inspected; inspect locally.")
    return result
