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

SCHEMA_VERSION = 4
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
            if version <= 3:
                db.execute("""CREATE TABLE checkpoint_plans (
                    session_id TEXT NOT NULL REFERENCES sessions(session_id),
                    operation_id TEXT NOT NULL, iteration INTEGER NOT NULL,
                    commit_sha TEXT NOT NULL, tree_sha TEXT NOT NULL,
                    PRIMARY KEY(session_id, operation_id))""")
                db.execute("""CREATE TABLE workspace_releases (
                    session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
                    revision INTEGER NOT NULL, branch TEXT NOT NULL,
                    commit_sha TEXT NOT NULL, status TEXT NOT NULL)""")
                db.execute("PRAGMA user_version=4")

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
                state.session_id, 0, profile_json(profile), state.model_dump_json(), task_text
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

    @staticmethod
    def _bound_profile(row, session_id: str) -> ProjectProfile:
        profile = ProjectProfile.model_validate_json(row["profile_json"])
        state = RunState.model_validate_json(row["state_json"])
        if (state.session_id != session_id or state.revision != row["revision"]
                or state.profile_digest != profile_digest(profile)):
            raise StateConflict("Stored profile or session binding mismatch")
        return profile

    def get_profile(self, session_id: str) -> ProjectProfile:
        with self.connection() as db:
            row = db.execute("SELECT revision,profile_json,state_json FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if row is None:
            raise KeyError(session_id)
        return self._bound_profile(row, session_id)

    def recent_project_profiles(self) -> list[dict]:
        """Latest profile per exact stored root, from at most 100 recent sessions.

        Read-only history, not a separate mutable profile catalog. No task text,
        raw logs or approval state is returned.
        """
        with self.connection() as db:
            rows = db.execute("""SELECT session_id,revision,profile_json,state_json
                FROM sessions ORDER BY rowid DESC LIMIT 100""").fetchall()
        seen = set()
        result = []
        for row in rows:
            session_id = row["session_id"]
            profile = self._bound_profile(row, session_id)
            root = profile.project.root
            if root in seen:
                continue
            seen.add(root)
            result.append({"session_id": session_id, "name": profile.project.name,
                           "root": root, "digest": profile_digest(profile)})
            if len(result) == 20:
                break
        return result

    def reusable_profile(self, session_id: str) -> dict:
        source = self.get_profile(session_id)
        raw = source.model_dump()
        raw["verification"]["mode"] = "blocked"
        raw["security"]["require_network_denial"] = True
        safe = ProjectProfile.model_validate(raw)
        return {"profile": safe.model_dump(mode="json"), "source_digest": profile_digest(source)}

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
        report = VerificationReport.model_validate_json(row["report_json"])
        if report.session_id != session_id or report.iteration != iteration:
            raise StateConflict("Stored report identity mismatch")
        return report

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
            rows = db.execute("SELECT session_id,revision,state_json FROM sessions ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
        states = []
        for row in rows:
            state = RunState.model_validate_json(row["state_json"])
            if state.session_id != row["session_id"] or state.revision != row["revision"]:
                raise StateConflict("Stored session identity or revision mismatch")
            states.append(state)
        return states


    def event_state(self, session_id: str, revision: int) -> RunState:
        with self.connection() as db:
            row = db.execute("SELECT state_json FROM events WHERE session_id=? AND revision=?",
                             (session_id, revision)).fetchone()
        if row is None:
            raise StateConflict("Required event missing")
        state = RunState.model_validate_json(row["state_json"])
        if state.session_id != session_id or state.revision != revision:
            raise StateConflict("Stored event identity mismatch")
        return state

    def iteration_evidence(self, session_id: str, iteration: int) -> dict:
        import json
        with self.connection() as db:
            rows = db.execute("""SELECT operation_id,evidence_json FROM verification_evidence
                WHERE session_id=? AND iteration=? LIMIT 2""", (session_id, iteration)).fetchall()
        if len(rows) != 1:
            raise StateConflict("Unique verification evidence required")
        evidence = json.loads(rows[0]["evidence_json"])
        if evidence.get("operation_id") != rows[0]["operation_id"]:
            raise StateConflict("Verification operation mismatch")
        return evidence

    def get_evidence(self, state: RunState) -> dict:
        import json
        if state.state != "VERIFYING" or not state.pending_operation_id:
            raise StateConflict("Verification operation required")
        with self.connection() as db:
            row = db.execute("""SELECT iteration,evidence_json FROM verification_evidence
                WHERE session_id=? AND operation_id=?""",
                (state.session_id, state.pending_operation_id)).fetchone()
        if row is None or row["iteration"] != state.iteration:
            raise StateConflict("Required verification evidence missing")
        return json.loads(row["evidence_json"])

    def _assert_current(self, db, state):
        row = db.execute("SELECT revision,state_json FROM sessions WHERE session_id=?",
                         (state.session_id,)).fetchone()
        if (row is None or row["revision"] != state.revision
                or RunState.model_validate_json(row["state_json"]) != state):
            raise StateConflict("Session changed before durable operation")

    def record_checkpoint_plan(self, state, commit, tree):
        from .contracts import GitId
        from pydantic import TypeAdapter
        for value in (commit, tree):
            TypeAdapter(GitId).validate_python(value, strict=True)
        if state.state != "ACCEPTING" or not state.pending_operation_id:
            raise StateConflict("Checkpoint intent required")
        with self.connection(write=True) as db:
            self._assert_current(db, state)
            db.execute("INSERT INTO checkpoint_plans VALUES (?,?,?,?,?)",
                       (state.session_id, state.pending_operation_id, state.iteration, commit, tree))

    def get_checkpoint_plan(self, state):
        with self.connection() as db:
            row = db.execute("""SELECT iteration,commit_sha,tree_sha FROM checkpoint_plans
                WHERE session_id=? AND operation_id=?""",
                (state.session_id, state.pending_operation_id)).fetchone()
        if row is None or row["iteration"] != state.iteration:
            raise StateConflict("Durable checkpoint plan missing")
        return dict(row)

    def get_release(self, session_id):
        with self.connection() as db:
            row = db.execute("SELECT revision,branch,commit_sha,status FROM workspace_releases WHERE session_id=?",
                             (session_id,)).fetchone()
        return dict(row) if row else None

    def begin_release(self, state, branch):
        if state.state not in TERMINAL or state.pending_operation_id:
            raise StateConflict("Terminal session required")
        with self.connection(write=True) as db:
            self._assert_current(db, state)
            db.execute("INSERT INTO workspace_releases VALUES (?,?,?,?,?)",
                       (state.session_id, state.revision, branch, state.last_accepted_commit, "started"))

    def finish_release(self, state, branch):
        with self.connection(write=True) as db:
            self._assert_current(db, state)
            result = db.execute("""UPDATE workspace_releases SET status='completed'
                WHERE session_id=? AND revision=? AND branch=? AND commit_sha=? AND status='started'""",
                (state.session_id, state.revision, branch, state.last_accepted_commit))
            if result.rowcount != 1:
                raise StateConflict("Release intent mismatch")
