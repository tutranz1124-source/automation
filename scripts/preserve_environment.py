"""Preserve a local venv without running its Python or deleting anything.

Only the checkout's .venv is renamed. This does not repair runtime data,
prove process shutdown, or make a relocated venv usable at its new path.
"""
import argparse
import json
import os
from pathlib import Path
import stat
import sys
import uuid


def local_info(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError("Redirected environment path")
    return info


def preserve(root, *, confirmed=False):
    if confirmed is not True:
        raise ValueError("Stop all orchestrator and Python processes using this environment first")
    root = Path(root).absolute()
    if root.resolve(strict=True) != root or not stat.S_ISDIR(local_info(root).st_mode):
        raise ValueError("Checkout must be a canonical directory")
    if not stat.S_ISREG(local_info(root / "pyproject.toml").st_mode):
        raise ValueError("Expected application checkout")
    source = root / ".venv"
    if not stat.S_ISDIR(local_info(source).st_mode):
        raise ValueError("Expected a local virtual environment directory")
    config = local_info(source / "pyvenv.cfg")
    if not stat.S_ISREG(config.st_mode) or config.st_nlink != 1:
        raise ValueError("Virtual environment marker is not a regular private file")
    # Do not follow the old environment's interpreter, execute code from it,
    # recurse through its contents, or remove files. A same-account hostile
    # concurrent writer is outside the supported offline maintenance model.
    target = root / (".venv-recovery-" + uuid.uuid4().hex)
    try:
        target.lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError("Recovery destination already exists")
    # Windows rename refuses an existing destination. Never use replace().
    source.rename(target)
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-stopped", action="store_true")
    args = parser.parse_args(argv)
    if sys.version_info < (3, 11):
        parser.error("Python 3.11 or newer is required")
    try:
        target = preserve(Path(__file__).resolve().parents[1],
                          confirmed=args.confirm_stopped)
    except (OSError, ValueError) as exc:
        print("Environment not preserved; inspect the local checkout: " + type(exc).__name__,
              file=sys.stderr)
        return 1
    print(json.dumps({"environment_preserved": True, "saved_path": str(target),
                      "installation_performed": False, "runtime_recovery_performed": False,
                      "process_quiescence_verified": False}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
