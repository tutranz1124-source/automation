"""Test the release report wrapper without running the application recursively."""
import importlib.util
from pathlib import Path
import subprocess
import pytest
from types import SimpleNamespace


SPEC = importlib.util.spec_from_file_location(
    "release_gate", Path(__file__).resolve().parents[1] / "scripts" / "verify_release.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)


def test_clean_checkout_and_all_checks(monkeypatch, tmp_path):
    monkeypatch.setattr(gate, "git_identity", lambda root: ("a" * 40, True))
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(gate.subprocess, "run", run)
    result = gate.execute(tmp_path, "a" * 40)
    assert result["offline_checks_passed"]
    assert len(calls) == len(gate.CHECKS)
    assert not result["stable_release_approved"]
    assert not result["live_provider_verified"]


def test_dirty_or_wrong_commit_never_executes(monkeypatch, tmp_path):
    monkeypatch.setattr(gate, "git_identity", lambda root: ("a" * 40, False))
    assert gate.execute(tmp_path)["checks"] == []
    monkeypatch.setattr(gate, "git_identity", lambda root: ("a" * 40, True))
    assert gate.execute(tmp_path, "b" * 40)["checks"] == []


def test_nonzero_exit_is_not_success(monkeypatch, tmp_path):
    monkeypatch.setattr(gate, "git_identity", lambda root: ("a" * 40, True))
    monkeypatch.setattr(gate.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1))
    result = gate.execute(tmp_path)
    assert not result["offline_checks_passed"]
    assert all(row["status"] == "failed" for row in result["checks"])


def test_timeout_stops_further_checks(monkeypatch, tmp_path):
    monkeypatch.setattr(gate, "git_identity", lambda root: ("a" * 40, True))
    def run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
    monkeypatch.setattr(gate.subprocess, "run", run)
    result = gate.execute(tmp_path)
    assert not result["offline_checks_passed"]
    assert len(result["checks"]) == 1
    assert result["checks"][0]["status"] == "timeout"


def test_changed_source_after_checks_blocks_pass(monkeypatch, tmp_path):
    identities = iter([("a" * 40, True), ("b" * 40, True)])
    monkeypatch.setattr(gate, "git_identity", lambda root: next(identities))
    monkeypatch.setattr(gate.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))
    assert not gate.execute(tmp_path)["offline_checks_passed"]


def fixture_git(root):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.STDOUT)
    git("init", "--quiet", "--template=")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "core.autocrlf", "false")
    (root / "a.txt").write_bytes(b"old\n")
    git("add", "a.txt")
    git("commit", "--quiet", "-m", "fixture")
    return git


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_real_hidden_index_flag_blocks_gate(tmp_path, flag):
    git = fixture_git(tmp_path)
    head, clean = gate.git_identity(tmp_path)
    assert clean
    git("update-index", flag, "a.txt")
    (tmp_path / "a.txt").write_bytes(b"new\n")
    assert git("status", "--porcelain") == b""
    assert gate.git_identity(tmp_path) == (head, False)
    assert gate.execute(tmp_path)["checks"] == []


def test_real_git_environment_cannot_redirect_identity(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    fixture_git(a); git_b = fixture_git(b)
    (b / "a.txt").write_bytes(b"different\n")
    git_b("add", "a.txt"); git_b("commit", "--quiet", "-m", "different")
    expected = gate.git_identity(a)
    assert expected[0] != gate.git_identity(b)[0]
    monkeypatch.setenv("GIT_DIR", str(b / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(b))
    assert gate.git_identity(a) == expected


def test_subdirectory_not_repository_root(tmp_path):
    fixture_git(tmp_path)
    sub = tmp_path / "sub"
    sub.mkdir()
    with pytest.raises(ValueError, match="repository root"):
        gate.git_identity(sub)
