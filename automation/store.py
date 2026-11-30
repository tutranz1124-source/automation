"""SQLite state/event foundation with atomic revision updates.

The store persists intent, not proof of Git or process effects. Transition
legality and external recovery are enforced by the future orchestrator.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from .config import profile_digest, profile_json
from .contracts import ProjectProfile, RunState, VerificationReport
from .paths import validate_db_path

SCHEMA_VERSION = 3
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED"}


class StateConflict(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StateStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connection(self, *, write=False):
        validate_db_path(self.path)
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            if write:
                db.rollback()
            raise
        finally:
            db.close()

    def initialize(self):
        with self.connection(write=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION or version < 0:
                raise RuntimeError("Unsupported database schema")
            if version == 0:
                db.execute("""CREATE TABLE sessions (
                    session_id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
                    profile_json TEXT NOT NULL, state_json TEXT NOT NULL
                )""")
                db.execute("""CREATE TABLE events (
                    session_id TEXT NOT NULL REFERENCES sessions(session_id),
                    revision INTEGER NOT NULL, prior_state TEXT,
                    new_state TEXT NOT NULL, operation_id TEXT,
                    outcome TEXT NOT NULL, created_at TEXT NOT NULL,
                    state_json TEXT NOT NULL, PRIMARY KEY(session_id, revision)
                )""")
                db.execute("PRAGMA user_version=1")
            if version <= 1:
                db.execute("""CREATE TABLE iteration_reports (
                    session_id TEXT NOT NULL REFERENCES sessions(session_id),
                    iteration INTEGER NOT NULL, report_json TEXT NOT NULL,
                    PRIMARY KEY(session_id, iteration)
                )""")
                db.execute("""CREATE TABLE verification_evidence (
                    session_id TEXT NOT NULL REFERENCES sessions(session_id),
                    operation_id TEXT NOT NULL, iteration INTEGER NOT NULL,
                    evidence_json TEXT NOT NULL,
                    PRIMARY KEY(session_id, operation_id)
                )""")
                db.execute("PRAGMA user_version=2")
            if version <= 2:
                db.execute("ALTER TABLE sessions ADD COLUMN task_text TEXT NOT NULL DEFAULT ''")
                db.execute("PRAGMA user_version=3")

    @staticmethod
    def _event(db, state, prior, outcome, operation_id):
        db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (
            state.session_id, state.revision, prior, state.state, operation_id,
            outcome, state.updated_at, state.model_dump_json()
        ))

    def create(self, state: RunState, profile: ProjectProfile, *, task_text: str = "") -> RunState:
        if not isinstance(task_text, str) or len(task_text) > 16000 or "\x00" in task_text:
            raise ValueError("Invalid task text")
        if (state.state != "INITIALIZED" or state.revision != 0 or state.iteration != 0
                or state.consecutive_failures != 0 or state.pending_operation_id is not None
                or state.candidate_commit is not None or state.stop_reason is not None
                or state.original_commit != state.last_accepted_commit
                or state.profile_digest != profile_digest(profile)):
            raise ValueError("Invalid initial state or profile digest")
        state = RunState.model_validate({**state.model_dump(), "updated_at": utc_now()})
        with self.connection(write=True) as db:
            db.execute("INSERT INTO sessions (session_id, revision, profile_json, state_json, task_text) VALUES (?, ?, ?, ?, ?)", (
                state.session_id, 0, profile_json(profile), state.model_dump_json(), task_text)
            ))
            self._event(db, state, None, "created", None)
        return state

    def get(self, session_id: str) -> RunState:
        with self.connection() as db:
            row = db.execute("SELECT revision,state_json FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if row is None:
            raise KeyError(session_id)
        state = RunState.model_validate_json(row["state_json"])
        if state.session_id != session_id or state.revision != row["revision"]:
            raise StateConflict("Stored session identity or revision mismatch")
        return state

    def get_profile(self, session_id: str) -> ProjectProfile:
        with self.connection() as db:
            row = db.execute("SELECT revision,profile_json,state_json FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if row is None:
            raise KeyError(session_id)
        profile = ProjectProfile.model_validate_json(row["profile_json"])
        state = RunState.model_validate_json(row["state_json"])
        if (state.session_id != session_id or state.revision != row["revision"]
                or state.profile_digest != profile_digest(profile)):
            raise StateConflict("Stored profile or session binding mismatch")
        return profile

    def save(self, state: RunState, *, expected_revision: int, outcome: str,
             report: VerificationReport | None = None) -> RunState:
        if state.revision != expected_revision or not outcome or len(outcome) > 256:
            raise ValueError("Invalid revision or outcome")
        with self.connection(write=True) as db:
            row = db.execute("SELECT revision, state_json FROM sessions WHERE session_id=?",
                             (state.session_id,)).fetchone()
            if row is None or row["revision"] != expected_revision:
                raise StateConflict("Session revision changed or session is missing")
            prior = RunState.model_validate_json(row["state_json"])
            if prior.session_id != state.session_id or prior.revision != expected_revision:
                raise StateConflict("Stored session identity or revision mismatch")
            for field in ("schema_version", "session_id", "task_id", "project_id",
                          "original_commit", "worktree_id", "profile_digest"):
                if getattr(state, field) != getattr(prior, field):
                    raise ValueError("Immutable session identity changed")
            if prior.state in TERMINAL or state.iteration < prior.iteration:
                raise ValueError("Terminal state or iteration regression")
            if state.state in TERMINAL and state.pending_operation_id is not None:
                raise ValueError("Terminal state cannot have a pending operation")
            updated = RunState.model_validate({
                **state.model_dump(), "revision": expected_revision + 1, "updated_at": utc_now()
            })
            result = db.execute("UPDATE sessions SET revision=?, state_json=? WHERE session_id=? AND revision=?",
                                (updated.revision, updated.model_dump_json(), updated.session_id, expected_revision))
            if result.rowcount != 1:
                raise StateConflict("Session revision changed")
            self._event(db, updated, prior.state, outcome,
                        updated.pending_operation_id or prior.pending_operation_id)
            if report is not None:
                report = VerificationReport.model_validate(report.model_dump())
                if (updated.state != "REPORTING" or report.session_id != updated.session_id
                        or report.task_id != updated.task_id or report.iteration != updated.iteration):
                    raise ValueError("Report binding mismatch")
                db.execute("INSERT INTO iteration_reports VALUES (?,?,?)",
                           (updated.session_id, updated.iteration, report.model_dump_json()))
        return updated

    def history(self, session_id: str, *, after_revision: int = -1, limit: int = 100) -> list[dict]:
        if not 1 <= limit <= 1000:
            raise ValueError("Invalid history limit")
        with self.connection() as db:
            rows = db.execute("""SELECT revision, prior_state, new_state, operation_id, outcome, created_at
                FROM events WHERE session_id=? AND revision>? ORDER BY revision LIMIT ?""",
                              (session_id, after_revision, limit)).fetchall()
        return [dict(row) for row in rows]

    def record_evidence(self, state: RunState, evidence_json: str) -> None:
        """Record exact verification operation before any acceptance."""
        if state.state != "VERIFYING" or not state.pending_operation_id:
            raise ValueError("Verification intent required")
        with self.connection(write=True) as db:
            row = db.execute("SELECT state_json FROM sessions WHERE session_id=?",
                             (state.session_id,)).fetchone()
            if row is None or RunState.model_validate_json(row["state_json"]) != state:
                raise StateConflict("Verification state changed")
            db.execute("INSERT INTO verification_evidence VALUES (?,?,?,?)",
                       (state.session_id, state.pending_operation_id, state.iteration, evidence_json))

    def get_report(self, session_id: str, iteration: int) -> VerificationReport:
        with self.connection() as db:
            row = db.execute("SELECT report_json FROM iteration_reports WHERE session_id=? AND iteration=?",
                             (session_id, iteration)).fetchone()
        if row is None:
            raise KeyError((session_id, iteration))
        return VerificationReport.model_validate_json(row["report_json"])

    def get_task(self, session_id: str) -> str:
        with self.connection() as db:
            row = db.execute("SELECT task_text FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if row is None:
            raise KeyError(session_id)
        return row["task_text"]

    def list_sessions(self, *, limit: int = 100) -> list[RunState]:
        if not 1 <= limit <= 1000:
            raise ValueError("Invalid session limit")
        with self.connection() as db:
            rows = db.execute("SELECT state_json FROM sessions ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
        return [RunState.model_validate_json(row["state_json"]) for row in rows]
