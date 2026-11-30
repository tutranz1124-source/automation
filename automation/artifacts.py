"""Durable immutable payload receipts. External mutation is never retried blindly."""
from dataclasses import dataclass
import hashlib
import sqlite3
from pathlib import Path
from contextlib import contextmanager
from .contracts import PatchEnvelope
from .paths import validate_db_path


@dataclass(frozen=True)
class Receipt:
    envelope: PatchEnvelope
    digest: str
    data: bytes
    status: str
    tree: str | None
    operation: str | None


class ArtifactConflict(RuntimeError):
    pass


class ArtifactStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _db(self, *, write=True):
        validate_db_path(self.path)
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            if write:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("PRAGMA query_only=ON")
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
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS patch_receipts_v1 (
                session TEXT NOT NULL, iteration INTEGER NOT NULL,
                envelope TEXT NOT NULL, digest TEXT NOT NULL, payload BLOB NOT NULL,
                status TEXT NOT NULL, tree TEXT, operation TEXT,
                PRIMARY KEY(session, iteration), UNIQUE(session, digest)
            )""")

    @staticmethod
    def _load(db, session, iteration):
        row = db.execute("""SELECT envelope,digest,payload,status,tree,operation
            FROM patch_receipts_v1 WHERE session=? AND iteration=?""", (session, iteration)).fetchone()
        if row is None:
            raise KeyError((session, iteration))
        envelope = PatchEnvelope.model_validate_json(row[0])
        if (envelope.session_id != session or envelope.iteration != iteration
                or hashlib.sha256(row[2]).hexdigest() != row[1]):
            raise ArtifactConflict("Stored artifact integrity mismatch")
        return Receipt(envelope, *row[1:])

    def receive(self, envelope: PatchEnvelope, data: bytes, max_bytes: int) -> Receipt:
        envelope = PatchEnvelope.model_validate(envelope.model_dump())
        if envelope.artifact_type != "unified_diff" or not data or len(data) > max_bytes:
            raise ValueError("Unsupported or oversized artifact")
        digest = hashlib.sha256(data).hexdigest()
        with self._db() as db:
            try:
                existing = self._load(db, envelope.session_id, envelope.iteration)
            except KeyError:
                try:
                    db.execute("INSERT INTO patch_receipts_v1 VALUES (?,?,?,?,?,?,?,?)", (
                        envelope.session_id, envelope.iteration, envelope.model_dump_json(),
                        digest, data, "received", None, None))
                except sqlite3.IntegrityError as exc:
                    raise ArtifactConflict("Patch digest already consumed in session") from exc
            else:
                if existing.envelope != envelope or existing.digest != digest or existing.data != data:
                    raise ArtifactConflict("Iteration already bound to another artifact")
            return self._load(db, envelope.session_id, envelope.iteration)

    def get(self, session: str, iteration: int) -> Receipt:
        # A single SELECT observes a committed snapshot without reserving a writer lock.
        with self._db(write=False) as db:
            return self._load(db, session, iteration)

    def transition(self, session: str, iteration: int, expected: str, new: str,
                   operation: str, tree: str | None = None) -> Receipt:
        allowed = {("received", "applying"), ("received", "rejected"),
                   ("applying", "staged"), ("applying", "rejected"),
                   ("staged", "accepting"), ("staged", "rolling_back"),
                   ("accepting", "accepted"), ("rolling_back", "rolled_back")}
        if (expected, new) not in allowed or not operation:
            raise ValueError("Invalid receipt transition")
        with self._db() as db:
            prior = self._load(db, session, iteration)
            if prior.status != expected:
                raise ArtifactConflict("Receipt state changed; recovery may be required")
            if new in {"staged", "accepted"} and not tree:
                raise ValueError("Candidate tree required")
            if expected in {"applying", "accepting", "rolling_back"} and prior.operation != operation:
                raise ArtifactConflict("Operation identity changed")
            db.execute("""UPDATE patch_receipts_v1 SET status=?,tree=?,operation=?
                       WHERE session=? AND iteration=?""",
                       (new, tree if tree is not None else prior.tree, operation, session, iteration))
            return self._load(db, session, iteration)
