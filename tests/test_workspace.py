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
    (root / "src").mkdir()
    (root / "src" / "a.txt").write_text("original\n")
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
