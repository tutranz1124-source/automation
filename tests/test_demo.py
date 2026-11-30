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
