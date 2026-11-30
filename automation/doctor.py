"""Local diagnostics. No project, authentication, or provider is opened."""
from importlib import metadata
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

from .git import Git
from .verification import ApprovedCommand, _hash_file, run_trusted_posix


def diagnose(*, probe_runner=False):
    checks = {"python": sys.version_info >= (3, 11),
              "sqlite": sqlite3.sqlite_version_info >= (3, 24, 0)}
    versions = {"python": ".".join(map(str, sys.version_info[:3])), "sqlite": sqlite3.sqlite_version}
    packages = ["pydantic", "PyYAML", "fastapi", "uvicorn"]
    if os.name == "nt":
        packages.append("pywin32")
    for name in packages:
        try:
            versions[name] = metadata.version(name)
            checks[name] = True
        except metadata.PackageNotFoundError:
            checks[name] = False
    runner = run_trusted_posix
    checks["runner_available"] = os.name == "posix"
    if os.name == "nt":
        from .windows_runner import available, run_trusted_windows
        checks["runner_available"] = available()
        runner = run_trusted_windows
    with tempfile.TemporaryDirectory(prefix="automation-doctor-") as tmp:
        root = Path(tmp).resolve()
        hooks = root / "hooks"
        hooks.mkdir()
        try:
            git = Git(hooks)
            versions["git"] = git.line(root, "--version")
            checks["git"] = True
        except (OSError, ValueError, RuntimeError):
            checks["git"] = False
        if probe_runner:
            checks["runner_probe"] = False
            if checks["runner_available"]:
                # Use only this installation's own Python, not project commands.
                exe = Path(sys.executable).absolute()
                try:
                    command = ApprovedCommand("doctor", exe, _hash_file(exe),
                                              ("-c", "print('automation-runner-ok')"), True)
                    result = runner(command, root, root, timeout=10, max_bytes=1024)
                    checks["runner_probe"] = (result.status == "pass" and result.exit_code == 0
                                              and result.cleanup_confirmed
                                              and result.log.strip() == b"automation-runner-ok")
                except (OSError, ValueError, RuntimeError):
                    pass
    return {"ready": all(checks.values()), "platform": os.name, "checks": checks,
            "versions": versions, "runner_probe_requested": probe_runner,
            "sandbox_verified": False, "provider_verified": False}
