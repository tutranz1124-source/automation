"""Non-destructive repair preparation, with disposable directories only."""
import importlib.util
from pathlib import Path
import pytest

SPEC = importlib.util.spec_from_file_location(
    "preserve_environment", Path(__file__).resolve().parents[1] / "scripts" / "preserve_environment.py")
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


def fixture(root):
    (root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    source = root / ".venv"
    source.mkdir()
    (source / "pyvenv.cfg").write_text("home = fixture\n", encoding="utf-8")
    (source / "private.txt").write_bytes(b"keep")
    return source


def test_explicit_confirmation(tmp_path):
    source = fixture(tmp_path)
    with pytest.raises(ValueError):
        module.preserve(tmp_path)
    assert (source / "private.txt").read_bytes() == b"keep"


def test_preserve_without_deleting_or_touching_runtime(tmp_path):
    source = fixture(tmp_path)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "state.sqlite3").write_bytes(b"runtime fixture")
    saved = module.preserve(tmp_path, confirmed=True)
    assert not source.exists()
    assert saved.parent == tmp_path
    assert saved.name.startswith(".venv-recovery-")
    assert (saved / "private.txt").read_bytes() == b"keep"
    assert (runtime / "state.sqlite3").read_bytes() == b"runtime fixture"


def test_marker_required(tmp_path):
    source = fixture(tmp_path)
    (source / "pyvenv.cfg").unlink()
    with pytest.raises(OSError):
        module.preserve(tmp_path, confirmed=True)
    assert source.is_dir()


def test_existing_destination_not_replaced(tmp_path, monkeypatch):
    source = fixture(tmp_path)
    class Fixed:
        hex = "fixed"
    monkeypatch.setattr(module.uuid, "uuid4", lambda: Fixed())
    target = tmp_path / ".venv-recovery-fixed"
    target.mkdir()
    (target / "old.txt").write_bytes(b"previous")
    with pytest.raises(ValueError):
        module.preserve(tmp_path, confirmed=True)
    assert source.is_dir()
    assert (target / "old.txt").read_bytes() == b"previous"


def test_redirected_environment_rejected(tmp_path):
    source = fixture(tmp_path)
    actual = tmp_path / "actual"
    source.rename(actual)
    try:
        source.symlink_to(actual, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks unavailable")
    with pytest.raises(ValueError):
        module.preserve(tmp_path, confirmed=True)
    assert (actual / "private.txt").read_bytes() == b"keep"
