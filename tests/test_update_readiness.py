"""Preflight reads metadata without creating or migrating runtime data."""
import sqlite3
from automation.runtime import Runtime
from automation.store import StateStore, SCHEMA_VERSION
from automation.update_readiness import inspect_update


def test_confirmation_and_missing_runtime(tmp_path):
    root = tmp_path / "missing"
    assert not inspect_update(root)["metadata_ready"]
    assert inspect_update(root, confirmed=True)["metadata_ready"]
    assert not root.exists()


def test_initialized_runtime_is_not_changed(tmp_path):
    root = Runtime.initialize(tmp_path / "runtime").root
    path = root / "state.sqlite3"
    StateStore(path).initialize()
    before = path.read_bytes()
    report = inspect_update(root, confirmed=True)
    assert report["metadata_ready"]
    assert report["schema_version"] == SCHEMA_VERSION
    assert not report["backup_verified"]
    assert not report["process_quiescence_verified"]
    assert path.read_bytes() == before
    assert not (root / "state.sqlite3-journal").exists()


def test_older_schema_never_migrated(tmp_path):
    root = Runtime.initialize(tmp_path / "runtime").root
    path = root / "state.sqlite3"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version=3")
    db.close()
    before = path.read_bytes()
    result = inspect_update(root, confirmed=True)
    assert not result["metadata_ready"]
    assert result["schema_version"] == 3
    assert path.read_bytes() == before


def test_sidecar_blocks_offline_inspection(tmp_path):
    root = Runtime.initialize(tmp_path / "runtime").root
    StateStore(root / "state.sqlite3").initialize()
    journal = root / "state.sqlite3-journal"
    journal.write_bytes(b"fixture")
    assert not inspect_update(root, confirmed=True)["metadata_ready"]
    assert journal.read_bytes() == b"fixture"


def test_unresolved_provider_probe_blocks_update(tmp_path):
    from automation.codex_provider import AttemptLedger
    root = Runtime.initialize(tmp_path / "runtime").root
    store = StateStore(root / "state.sqlite3")
    store.initialize()
    AttemptLedger(store).begin_probe()
    report = inspect_update(root, confirmed=True)
    assert not report["metadata_ready"]
    assert any("compatibility probe" in issue for issue in report["blockers"])


def test_incomplete_runtime_is_not_treated_as_new(tmp_path):
    root = Runtime.initialize(tmp_path / "runtime").root
    assert not inspect_update(root, confirmed=True)["metadata_ready"]
