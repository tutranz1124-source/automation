"""Private bounded local execution log store. No automatic raw log export."""
from contextlib import closing
from pathlib import Path
import sqlite3
from .paths import validate_db_path


class ExecutionLogs:
    def __init__(self, path: Path):
        self.path = path

    def _connect(self):
        validate_db_path(self.path)
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("PRAGMA synchronous=FULL")
        return db

    def initialize(self):
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS execution_logs_v1 (
                session_id TEXT NOT NULL, iteration INTEGER NOT NULL,
                operation_id TEXT NOT NULL, command_name TEXT NOT NULL,
                status TEXT NOT NULL, exit_code INTEGER, duration_ms INTEGER NOT NULL,
                truncated INTEGER NOT NULL, cleanup_confirmed INTEGER NOT NULL,
                payload BLOB NOT NULL,
                PRIMARY KEY(session_id, iteration, operation_id, command_name))""")

    def record(self, state, command_name, result, limit):
        if not state.pending_operation_id or len(result.log) > limit:
            raise ValueError("Invalid execution log")
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO execution_logs_v1 VALUES (?,?,?,?,?,?,?,?,?,?)", (
                state.session_id, state.iteration, state.pending_operation_id, command_name,
                result.status, result.exit_code, result.duration_ms, int(result.truncated),
                int(result.cleanup_confirmed), result.log))

    def read(self, session, iteration, operation, command):
        with closing(self._connect()) as db:
            row = db.execute("""SELECT payload FROM execution_logs_v1 WHERE
                session_id=? AND iteration=? AND operation_id=? AND command_name=?""",
                (session, iteration, operation, command)).fetchone()
        if row is None:
            raise KeyError("Execution log not found")
        return bytes(row[0])
