"""Local offline acceptance gate; never invokes a provider or a target project."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


CHECKS = (
    ("dependencies", ("-m", "pip", "check"), 120),
    ("python_syntax", ("-m", "compileall", "-q", "automation", "tests"), 120),
    ("runner_probe", ("-m", "automation", "doctor", "--probe-runner"), 90),
    ("offline_demo", ("-m", "automation", "demo"), 300),
    ("regression", ("-m", "pytest", "-q"), 900),
)


def git_identity(root):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1"})
    def git(*args):
        return subprocess.run(["git", "-c", "core.fsmonitor=false",
                               "-c", "core.fscache=false", *args], cwd=root, env=env,
                              check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=30).stdout
    actual = Path(git("rev-parse", "--show-toplevel").decode("utf-8").rstrip("\r\n"))
    if actual.resolve(strict=True) != root.resolve(strict=True):
        raise ValueError("Expected repository root")
    head = git("rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
        raise ValueError("Invalid Git identity")
    entries = git("ls-files", "-v", "-z").split(b"\0")
    if any(entry and not entry.startswith(b"H ") for entry in entries):
        return head, False
    if git("ls-files", "--unmerged", "-z"):
        return head, False
    return head, not git("status", "--porcelain=v1", "--untracked-files=all")


def execute(root, expected_commit=None):
    report = {"offline_checks_passed": False, "commit": None, "checks": [],
              "browser_verified": False, "live_provider_verified": False,
              "stable_release_approved": False}
    try:
        head, clean = git_identity(root)
        report["commit"] = head
        report["source_clean_before"] = clean
        if not clean or (expected_commit is not None and head != expected_commit):
            report["blocker"] = "Source must be clean and match the expected commit"
            return report
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        report["blocker"] = "Git identity unavailable: " + type(exc).__name__
        return report
    for name, args, timeout in CHECKS:
        started = time.monotonic()
        print(f"\n=== {name} ===", file=sys.stderr, flush=True)
        row = {"name": name, "status": "failed", "exit_code": None}
        try:
            result = subprocess.run([sys.executable, *args], cwd=root,
                                    stdout=sys.stderr, stderr=sys.stderr,
                                    timeout=timeout, check=False)
            row["exit_code"] = result.returncode
            row["status"] = "passed" if result.returncode == 0 else "failed"
        except subprocess.TimeoutExpired:
            # Child process cleanup cannot be established by this wrapper.
            row["status"] = "timeout"
        except OSError:
            row["status"] = "unavailable"
        row["duration_seconds"] = round(time.monotonic() - started, 3)
        report["checks"].append(row)
        if row["status"] in {"timeout", "unavailable"}:
            report["blocker"] = "Check could not complete safely; inspect local processes"
            break
    try:
        final_head, clean = git_identity(root)
        report["source_unchanged"] = final_head == head and clean
    except (OSError, ValueError, subprocess.SubprocessError):
        report["source_unchanged"] = False
    report["offline_checks_passed"] = (report["source_unchanged"]
        and len(report["checks"]) == len(CHECKS)
        and all(row["status"] == "passed" for row in report["checks"]))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-commit", help="Exact full SHA of the checkout to verify")
    args = parser.parse_args(argv)
    if args.expected_commit and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", args.expected_commit):
        parser.error("Expected commit must be a full lowercase Git SHA")
    root = Path(__file__).resolve().parents[1]
    report = execute(root, args.expected_commit)
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0 if report["offline_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
