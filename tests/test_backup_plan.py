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
    workspace = engine.manager.worktrees / state.worktree_id
    (workspace / "src" / "a.txt").write_bytes(b"uncommitted\n")
    assert not inspect_backup(runtime.root, confirmed=True)["plan_ready"]
    assert (workspace / "src" / "a.txt").read_bytes() == b"uncommitted\n"
