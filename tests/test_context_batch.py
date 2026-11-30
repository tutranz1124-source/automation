import subprocess
from pathlib import Path

import pytest

from automation.context_batch import read_selected_blobs


class LocalGit:
    def __init__(self):
        self.calls = []

    def run(self, cwd, *args, data=None):
        self.calls.append(args)
        return subprocess.run(["git", "-C", str(cwd), *args], input=data,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout


@pytest.fixture
def repo(tmp_path):
    git = LocalGit()
    git.run(tmp_path, "init", "--quiet", "--template=")
    git.run(tmp_path, "config", "user.name", "Fixture")
    git.run(tmp_path, "config", "user.email", "fixture@example.invalid")
    git.run(tmp_path, "config", "core.autocrlf", "false")
    files = {"a.txt": b"hello\n", "with space.txt": "Tiếng Việt\n".encode(),
             "empty.txt": b"", "binary.txt": b"a\0b", "invalid.txt": b"\xff"}
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    git.run(tmp_path, "add", ".")
    git.run(tmp_path, "commit", "--quiet", "-m", "fixture")
    head = git.run(tmp_path, "rev-parse", "HEAD").decode().strip()
    git.calls.clear()
    return git, tmp_path, head


def test_exact_committed_content_two_calls(repo):
    git, root, head = repo
    (root / "a.txt").write_text("uncommitted")
    result = read_selected_blobs(git, root, head, ["a.txt", "with space.txt", "empty.txt"], 100)
    assert result == {"a.txt": "hello\n", "with space.txt": "Tiếng Việt\n", "empty.txt": ""}
    assert len(git.calls) == 2


@pytest.mark.parametrize("paths,limit", [(["missing"], 100), (["a.txt"], 1), (["bad\npath"], 100), (["binary.txt"], 100), (["invalid.txt"], 100)])
def test_reject_bad_context(repo, paths, limit):
    git, root, head = repo
    with pytest.raises(ValueError):
        read_selected_blobs(git, root, head, paths, limit)
    if paths in (["missing"], ["a.txt"]):
        assert len(git.calls) == 1


def test_empty_selection(repo):
    git, root, head = repo
    assert read_selected_blobs(git, root, head, [], 1) == {}
    assert not git.calls
