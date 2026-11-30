"""Backup inventory must not initialize storage or change retained Git history."""
from automation.backup_plan import inspect_backup
from automation.demo import _profile
from automation.runtime import Runtime
from automation.services import build_engine
from automation.store import StateStore


def test_missing_and_unconfirmed_runtime(tmp_path):
    root = tmp_path / "absent"
    assert not inspect_backup(root)["plan_ready"]
    assert not inspect_backup(root, confirmed=True)["plan_ready"]
    assert not root.exists()


def test_empty_runtime_inventory(tmp_path):
    root = Runtime.initialize(tmp_path / "runtime").root
    StateStore(root / "state.sqlite3").initialize()
    before = (root / "state.sqlite3").read_bytes()
    plan = inspect_backup(root, confirmed=True)
    assert plan["plan_ready"]
    assert plan["checkpoints"] == []
    assert not plan["backup_created"]
    assert not plan["restore_verified"]
    assert (root / "state.sqlite3").read_bytes() == before
    assert not (root / "empty-hooks").exists()


def test_paused_checkpoint_and_dirty_workspace(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    runtime = Runtime.initialize(tmp_path / "runtime")
    engine = build_engine(runtime)
    git = engine.manager.git
    git.run(origin, "init", "--quiet", "--template=")
    git.run(origin, "config", "--local", "user.name", "Backup Fixture")
    git.run(origin, "config", "--local", "user.email", "fixture@localhost.invalid")
    git.run(origin, "config", "--local", "core.autocrlf", "false")
    (origin / "src").mkdir()
    (origin / "src" / "a.txt").write_bytes(b"original\n")
    git.run(origin, "add", "--", "src/a.txt")
    git.run(origin, "commit", "--quiet", "-m", "Baseline")
    baseline = git.head(origin)
    state = engine.start(_profile(origin), confirmed=True, task_text="Backup fixture")
    assert not inspect_backup(runtime.root, confirmed=True)["plan_ready"]
    state = engine.pause(state.session_id)
    before = runtime.database.read_bytes()
    plan = inspect_backup(runtime.root, confirmed=True)
    assert plan["plan_ready"], plan["blockers"]
    assert len(plan["checkpoints"]) == 1
    item = plan["checkpoints"][0]
    assert item["accepted_commit"] == baseline
    assert item["original_commit"] == baseline
    assert item["branch"] == "automation/" + state.worktree_id
    assert not item["worktree_released"]
    assert runtime.database.read_bytes() == before
    assert git.head(origin) == baseline
    from automation.backup_package import create_checkpoint_backup, file_record
    import json
    destination = tmp_path / "checkpoint backup"
    backup = create_checkpoint_backup(runtime.root, destination, confirmed=True)
    assert backup["backup_created"], backup["blockers"]
    assert not backup["restore_verified"]
    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["checkpoints"][0]["accepted_commit"] == baseline
    assert manifest["checkpoints"][0]["bundle"] == "checkpoints/00001.bundle"
    for record in manifest["files"]:
        assert file_record(destination / record["path"]) == {k: record[k] for k in ("bytes", "sha256")}
    assert runtime.database.read_bytes() == before
    assert git.head(origin) == baseline
    from automation.backup_recovery import verify_backup, recover_backup
    assert verify_backup(destination)["backup_verified"]
    recovered = tmp_path / "recovered evidence"
    assert not recover_backup(destination, recovered, runtime.root)["recovery_created"]
    report = recover_backup(destination, recovered, runtime.root, confirmed=True)
    assert report["recovery_created"], report["blockers"]
    assert not report["resume_supported"]
    assert (recovered / "evidence" / "state.sqlite3").read_bytes() == before
    assert git.head(recovered / "repositories" / "00001.git") == baseline
    import pytest
    for offline in (destination, recovered, recovered / "evidence"):
        with pytest.raises(ValueError, match="cannot be used as a live runtime"):
            Runtime.initialize(offline)
    assert (recovered / "evidence" / "state.sqlite3").read_bytes() == before
    assert not recover_backup(destination, recovered, runtime.root, confirmed=True)["recovery_created"]
    assert not create_checkpoint_backup(runtime.root, destination, confirmed=True)["backup_created"]
    assert not create_checkpoint_backup(runtime.root, origin / "backup", confirmed=True)["backup_created"]
    assert not (origin / "backup").exists()
    workspace = engine.manager.worktrees / state.worktree_id
    (workspace / "src" / "a.txt").write_bytes(b"uncommitted\n")
    assert not inspect_backup(runtime.root, confirmed=True)["plan_ready"]
    assert (workspace / "src" / "a.txt").read_bytes() == b"uncommitted\n"

    from automation.maintenance import inspect_maintenance
    assert not inspect_maintenance(runtime.root, confirmed=True)["plan_ready"]
    (workspace / "src" / "a.txt").write_bytes(b"original\n")
    paused = inspect_maintenance(runtime.root, confirmed=True)
    assert paused["plan_ready"], paused["blockers"]
    assert paused["sessions"][0]["action"] == "retain_workspace"
    assert paused["release_candidate_count"] == 0
    state = engine.cancel_waiting(state.session_id)
    before_cancelled = runtime.database.read_bytes()
    terminal = inspect_maintenance(runtime.root, confirmed=True)
    assert terminal["plan_ready"], terminal["blockers"]
    assert terminal["release_candidate_count"] == 1
    assert terminal["sessions"][0]["action"] == "review_release"
    assert terminal["sessions"][0]["revision"] == state.revision
    assert terminal["candidate_measurements_complete"]
    assert terminal["measured_candidate_bytes"] >= len(b"original\n")
    assert runtime.database.read_bytes() == before_cancelled
    assert workspace.exists()
    assert not terminal["cleanup_performed"]
    engine.release(state.session_id, confirmed=True)
    released = inspect_maintenance(runtime.root, confirmed=True)
    assert released["plan_ready"], released["blockers"]
    assert released["sessions"][0]["action"] == "already_released"
    assert released["release_candidate_count"] == 0
    assert git.head(origin) == baseline
    assert engine.release(state.session_id, confirmed=True) == item["branch"]
    git.run(origin, "update-ref", "-d", "refs/heads/" + item["branch"], baseline)
    with pytest.raises(RuntimeError):
        engine.release(state.session_id, confirmed=True)
    assert not inspect_backup(runtime.root, confirmed=True)["plan_ready"]


def test_backup_requires_confirmation_and_new_separate_destination(tmp_path):
    from automation.backup_package import create_checkpoint_backup
    root = Runtime.initialize(tmp_path / "runtime").root
    StateStore(root / "state.sqlite3").initialize()
    destination = tmp_path / "backup"
    assert not create_checkpoint_backup(root, destination)["backup_created"]
    assert not destination.exists()
    assert not create_checkpoint_backup(root, root / "backup", confirmed=True)["backup_created"]
    assert not (root / "backup").exists()
    report = create_checkpoint_backup(root, destination, confirmed=True)
    assert report["backup_created"], report["blockers"]
    assert (destination / "state.sqlite3").read_bytes() == (root / "state.sqlite3").read_bytes()
    assert (destination / "manifest.json").is_file()


def test_backup_verifier_rejects_tampering_and_unexpected_files(tmp_path):
    from automation.backup_package import create_checkpoint_backup
    from automation.backup_recovery import verify_backup, recover_backup
    root = Runtime.initialize(tmp_path / "runtime").root
    StateStore(root / "state.sqlite3").initialize()
    source = tmp_path / "backup"
    assert create_checkpoint_backup(root, source, confirmed=True)["backup_created"]
    assert verify_backup(source)["backup_verified"]
    extra = source / "unexpected.txt"
    extra.write_bytes(b"extra")
    assert not verify_backup(source)["backup_verified"]
    extra.unlink()
    path = source / "state.sqlite3"
    path.write_bytes(path.read_bytes() + b"tampered")
    assert not verify_backup(source)["backup_verified"]
    destination = tmp_path / "recovery"
    assert not recover_backup(source, destination, root, confirmed=True)["recovery_created"]
    assert not destination.exists()


def test_maintenance_requires_confirmation_and_preserves_empty_runtime(tmp_path):
    from automation.maintenance import inspect_maintenance
    root = Runtime.initialize(tmp_path / "runtime").root
    StateStore(root / "state.sqlite3").initialize()
    before = (root / "state.sqlite3").read_bytes()
    assert not inspect_maintenance(root)["plan_ready"]
    report = inspect_maintenance(root, confirmed=True)
    assert report["plan_ready"]
    assert report["release_candidate_count"] == 0
    assert report["sessions"] == []
    assert report["candidate_measurements_complete"]
    assert not report["backup_verified"]
    assert (root / "state.sqlite3").read_bytes() == before


def test_partial_backup_marker_prevents_runtime_initialization(tmp_path, monkeypatch):
    import pytest
    from automation import backup_package
    root = Runtime.initialize(tmp_path / "runtime").root
    StateStore(root / "state.sqlite3").initialize()
    source = tmp_path / "failed-backup"

    def fail_copy(*args):
        raise OSError("fixture interruption")

    monkeypatch.setattr(backup_package, "copy_database", fail_copy)
    report = backup_package.create_checkpoint_backup(root, source, confirmed=True)
    assert not report["backup_created"]
    assert (source / "manifest.pending").is_file()
    assert not (source / "manifest.json").exists()
    with pytest.raises(ValueError, match="cannot be used as a live runtime"):
        Runtime.initialize(source)
    assert not (source / "state.sqlite3").exists()
