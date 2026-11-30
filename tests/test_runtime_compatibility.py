from pathlib import Path
import os

from automation.doctor import diagnose
from automation.verification import find_windows_executable


def test_native_lookup_no_cwd_or_script_fallback(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    other = tmp_path / "trusted path"
    other.mkdir()
    monkeypatch.chdir(cwd)
    (cwd / "python.exe").write_bytes(b"not an executable")
    (other / "python.cmd").write_bytes(b"not a native executable")
    assert find_windows_executable("python", [Path("."), other]) is None
    candidate = other / "python.exe"
    candidate.write_bytes(b"fixture")
    candidate.chmod(0o700)
    assert find_windows_executable("python", [Path("."), other]) == candidate
    assert find_windows_executable("python.cmd", [other]) is None
    assert find_windows_executable("../python", [other]) is None


def test_doctor_is_local_only():
    result = diagnose()
    assert result["runner_probe_requested"] is False
    assert result["sandbox_verified"] is False
    assert result["provider_verified"] is False
    assert "runner_probe" not in result["checks"]


def test_doctor_cli(capsys):
    from automation.cli import main
    import json
    code = main(["doctor"])
    result = json.loads(capsys.readouterr().out)
    assert code == (0 if result["ready"] else 1)
    assert not result["provider_verified"]


def _mock_doctor_runner(monkeypatch, tmp_path, runner):
    from automation import doctor
    from automation import windows_runner
    root = tmp_path / "probe"
    root.mkdir()
    monkeypatch.setattr(doctor.tempfile, "mkdtemp", lambda **kw: str(root))
    if os.name == "nt":
        monkeypatch.setattr(windows_runner, "available", lambda: True)
        monkeypatch.setattr(windows_runner, "run_trusted_windows", runner)
    else:
        monkeypatch.setattr(doctor, "run_trusted_posix", runner)
    return root


def test_doctor_retains_uncertain_probe(monkeypatch, tmp_path):
    from types import SimpleNamespace

    def runner(*args, **kwargs):
        return SimpleNamespace(status="blocked", exit_code=None,
                               cleanup_confirmed=False, log=b"")

    root = _mock_doctor_runner(monkeypatch, tmp_path, runner)
    result = diagnose(probe_runner=True)
    assert not result["ready"]
    assert not result["checks"]["runner_probe"]
    assert not result["checks"]["scratch_cleanup"]
    assert result["retained_directory"] == str(root.resolve())
    assert root.exists()


def test_doctor_retains_probe_on_runner_exception(monkeypatch, tmp_path):
    def runner(*args, **kwargs):
        raise OSError("injected process failure")

    root = _mock_doctor_runner(monkeypatch, tmp_path, runner)
    result = diagnose(probe_runner=True)
    assert not result["ready"]
    assert result["retained_directory"] == str(root.resolve())
    assert root.exists()


def test_doctor_removes_confirmed_probe(monkeypatch, tmp_path):
    from types import SimpleNamespace

    def runner(*args, **kwargs):
        return SimpleNamespace(status="pass", exit_code=0,
                               cleanup_confirmed=True, log=b"automation-runner-ok\n")

    root = _mock_doctor_runner(monkeypatch, tmp_path, runner)
    result = diagnose(probe_runner=True)
    assert result["checks"]["runner_probe"]
    assert result["checks"]["scratch_cleanup"]
    assert result["retained_directory"] is None
    assert not root.exists()
