"""Read-only installation identity for a trusted source checkout.

This is not a dependency audit, release signature or proof of runtime health.
No target repository, provider, runtime database, network or update is accessed.
"""
from importlib import metadata, util
import json
from pathlib import Path
import subprocess
import sys
import tomllib

from verify_release import git_identity


def report(root):
    result = {
        "installation_consistent": False,
        "source_commit": None,
        "source_clean": None,
        "checkout_version": None,
        "installed_version": None,
        "module_from_checkout": False,
        "python_version": ".".join(map(str, sys.version_info[:3])),
        "virtual_environment": sys.prefix != sys.base_prefix,
        "stable_release_approved": False,
    }
    try:
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        result["checkout_version"] = project["version"]
        result["installed_version"] = metadata.version(project["name"])
        spec = util.find_spec("automation")
        result["module_from_checkout"] = bool(
            spec and spec.origin and
            Path(spec.origin).resolve(strict=True) == (root / "automation" / "__init__.py").resolve(strict=True)
        )
        result["installation_consistent"] = (
            result["checkout_version"] == result["installed_version"]
            and result["module_from_checkout"]
            and sys.version_info >= (3, 11)
        )
    except (OSError, ValueError, KeyError, ImportError):
        result["installation_consistent"] = False

    try:
        result["source_commit"], result["source_clean"] = git_identity(root)
    except (OSError, ValueError, subprocess.SubprocessError):
        # An unpacked source archive can still have a consistent installation.
        result["source_identity_available"] = False
    else:
        result["source_identity_available"] = True

    return result


if __name__ == "__main__":
    status = report(Path(__file__).resolve().parents[1])
    print(json.dumps(status, indent=2, ensure_ascii=True))
    if not status["installation_consistent"]:
        print("Installation identity mismatch. Run start.bat install from the intended checkout.",
              file=sys.stderr)
        raise SystemExit(1)
