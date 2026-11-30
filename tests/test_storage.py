from pathlib import Path
import os
import pytest

from automation.storage import storage_inventory
from automation.cli import main


def test_storage_counts_private_files_without_changes(tmp_path):
    root = tmp_path.resolve()
    (root / "state.sqlite3").write_bytes(b"abc")
    (root / "logs").mkdir()
    (root / "logs" / "test.sqlite3").write_bytes(b"12345")
    (root / "worktrees").mkdir()
    (root / "worktrees" / "session").mkdir()
    (root / "worktrees" / "session" / "source.txt").write_bytes(b"1234567")
    result = storage_inventory(root)
    assert result["complete"]
    assert result["total_bytes"] == 15
    assert result["categories"]["state"]["bytes"] == 3
    assert result["categories"]["logs"]["bytes"] == 5
    assert result["categories"]["worktrees"]["bytes"] == 7
    assert (root / "state.sqlite3").read_bytes() == b"abc"
    assert (root / "worktrees" / "session" / "source.txt").read_bytes() == b"1234567"


def test_storage_limit_reports_partial(tmp_path):
    for i in range(4):
        (tmp_path / str(i)).write_bytes(b"x")
    result = storage_inventory(tmp_path.resolve(), max_entries=2)
    assert not result["complete"]
    assert result["limit_reached"]
    assert result["entries_inspected"] == 2
    assert result["total_bytes"] == 2


def test_storage_does_not_follow_redirect(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.txt").write_bytes(b"private")
    try:
        (root / "logs").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink privileges unavailable")
    result = storage_inventory(root.resolve())
    assert not result["complete"]
    assert result["skipped_entries"] == 1
    assert result["total_bytes"] == 0


def test_storage_cli_does_not_create_missing_runtime(tmp_path):
    root = tmp_path / "missing"
    assert main(["--runtime", str(root), "storage"]) == 1
    assert not root.exists()


def test_storage_skips_hardlinked_files(tmp_path):
    root = tmp_path.resolve()
    original = root / "original.txt"
    original.write_bytes(b"private")
    try:
        os.link(original, root / "alias.txt")
    except OSError:
        pytest.skip("Hard links unavailable")
    (root / "regular.txt").write_bytes(b"123")
    result = storage_inventory(root)
    assert result["total_bytes"] == 3
    assert result["skipped_entries"] == 2
    assert not result["complete"]
    assert original.read_bytes() == b"private"
    assert (root / "alias.txt").read_bytes() == b"private"
