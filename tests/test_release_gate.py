"""Test the release report wrapper without running the application recursively."""
import importlib.util
from pathlib import Path
import subprocess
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
