import json
import os

import pytest

from automation.demo import run_demo
from automation.cli import main


@pytest.mark.skipif(os.name not in {"posix", "nt"}, reason="Unsupported runner")
def test_offline_demo():
    result = run_demo()
    assert result["passed"], result
    assert result["provider_calls"] == 3
    assert result["retained_directory"] is None
    assert result["live_provider_verified"] is False
    assert [x["verification"] for x in result["iterations"]] == ["pass", "fail", "pass"]
    assert result["checks"]["original_preserved"]
    assert result["checks"]["durable_release"]


def test_demo_cli_does_not_use_existing_runtime(tmp_path):
    path = tmp_path / "untouched"
    assert main(["--runtime", str(path), "demo"]) == 1
    assert not path.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows read-only file semantics")
def test_disposable_cleanup_removes_readonly_file(tmp_path):
    import stat
    from automation.demo import _remove_disposable_tree
    root = tmp_path / "fixture"
    root.mkdir()
    file = root / "object"
    file.write_bytes(b"fixture")
    file.chmod(stat.S_IREAD)
    try:
        _remove_disposable_tree(root)
        assert not root.exists()
    finally:
        if file.exists():
            file.chmod(stat.S_IREAD | stat.S_IWRITE)
