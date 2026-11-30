from pathlib import Path
import subprocess
import pytest

from automation.git import Git, GitError
from automation.paths import check_tree_paths, relative_path, safe_target
from automation.workspace import WorkspaceError, WorkspaceManager


def git(cwd, *args):
    return subprocess.check_output(["git", "-C", str(cwd), *args], stderr=subprocess.STDOUT)


@pytest.fixture
def fixture_repo(tmp_path):
    root = tmp_path / "origin"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "Fixture")
    git(root, "config", "user.email", "fixture@example.invalid")
    git(root, "config", "core.autocrlf", "false")
    (root / "src").mkdir()
    (root / "src" / "a.txt").write_bytes(b"original\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "initial")
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    worktrees = tmp_path / "worktrees"
    worktrees.mkdir()
    return root, WorkspaceManager(Git(hooks), worktrees)


@pytest.mark.parametrize("value", [
    "../x", "/x", "C:/x", "C:x", "a\\b", "//server/x", "a//b",
    "a/.git/config", "a/CON.txt", "a/COM¹", "a/aux", "a/file.",
    "a/file ", "a/file:stream", "a/GIT~1/config", "a/\x00",
])
def test_portable_paths(value):
    with pytest.raises(ValueError):
        relative_path(value)


def test_case_collisions():
    with pytest.raises(ValueError):
        check_tree_paths(["Src/a", "src/b"])


def test_safe_target(tmp_path):
    root = tmp_path.resolve()
    (root / "Src").mkdir()
    assert safe_target(root, "Src/new.txt") == root / "Src/new.txt"
    with pytest.raises(ValueError):
        safe_target(root, "src/new.txt")


def test_symlink(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    try:
        (root / "link").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ValueError):
        safe_target(root.resolve(), "link/escape.txt")


def test_worktree_isolation_and_lock(fixture_repo):
    root, manager = fixture_repo
    original = git(root, "rev-parse", "HEAD")
    managed = manager.create(root)
    assert (managed.path / "src" / "a.txt").read_text() == "original\n"
    assert git(root, "rev-parse", "HEAD") == original
    assert not git(root, "status", "--porcelain")
    with pytest.raises(WorkspaceError):
        manager.create(root)
    manager.release_clean(managed)
    assert not managed.path.exists()
    assert not (root / ".git" / "local-ai-orchestrator.lock").exists()
    assert git(root, "rev-parse", "HEAD") == original


def test_dirty_origin_is_preserved(fixture_repo):
    root, manager = fixture_repo
    (root / "src" / "a.txt").write_text("manual change")
    with pytest.raises(WorkspaceError):
        manager.create(root)
    assert (root / "src" / "a.txt").read_text() == "manual change"
    assert not (root / ".git" / "local-ai-orchestrator.lock").exists()


def test_dirty_managed_workspace_is_preserved(fixture_repo):
    root, manager = fixture_repo
    managed = manager.create(root)
    (managed.path / "src" / "a.txt").write_text("candidate")
    with pytest.raises(WorkspaceError):
        manager.release_clean(managed)
    assert (managed.path / "src" / "a.txt").read_text() == "candidate"
    assert (root / "src" / "a.txt").read_text() == "original\n"


def test_dangerous_config_rejected(fixture_repo):
    root, manager = fixture_repo
    git(root, "config", "filter.evil.smudge", "echo unwanted")
    with pytest.raises(GitError):
        manager.create(root)
    assert not (root / ".git" / "local-ai-orchestrator.lock").exists()


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_hidden_index_rejected(fixture_repo, flag):
    root, manager = fixture_repo
    workspace = manager.create(root)
    git(workspace.path, "update-index", flag, "src/a.txt")
    (workspace.path / "src/a.txt").write_text("hidden mutation")
    assert git(workspace.path, "status", "--porcelain") == b""
    with pytest.raises(GitError):
        manager.git.clean(workspace.path, include_ignored=True)
    with pytest.raises(GitError):
        manager.release_clean(workspace)
    assert (workspace.path / "src/a.txt").read_text() == "hidden mutation"


def test_mismatched_worktree_backlink(fixture_repo):
    root, manager = fixture_repo
    workspace = manager.create(root)
    marker = root / ".git" / "worktrees" / workspace.lock_token / "gitdir"
    marker.write_text(str(root / ".git") + "\n", encoding="utf-8")
    with pytest.raises(WorkspaceError):
        manager.assert_owned(workspace)
    assert workspace.path.exists()


def test_runtime_overlap_refused_before_repository_mutation(tmp_path, fixture_repo):
    origin, original_manager = fixture_repo
    from automation.runtime import Runtime
    from automation.services import build_engine
    runtime = Runtime.initialize(tmp_path / "runtime")
    engine = build_engine(runtime)
    nested = runtime.root / "inbox" / "repo"
    nested.mkdir()
    git(nested, "init", "-q")
    with pytest.raises(WorkspaceError, match="outside the origin"):
        engine.manager.create(nested)
    assert not (nested / ".git" / "local-ai-orchestrator.lock").exists()
    assert not list(engine.manager.worktrees.iterdir())
    inside = Runtime.initialize(origin / "private-runtime")
    with pytest.raises(WorkspaceError, match="outside the origin"):
        build_engine(inside).manager.create(origin)
    assert not (origin / ".git" / "local-ai-orchestrator.lock").exists()


def test_repository_lock_hardlink_is_rejected(fixture_repo, tmp_path):
    import os
    origin, manager = fixture_repo
    workspace = manager.create(origin)
    lock = manager._lock_path(workspace.common_dir)
    other = tmp_path / "shared-lock"
    try:
        os.link(lock, other)
    except OSError:
        pytest.skip("Hard links unavailable")
    with pytest.raises(WorkspaceError, match="Invalid repository lock"):
        manager.assert_owned(workspace)
    assert lock.exists() and other.exists()
