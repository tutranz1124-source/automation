"""Foundation-only CLI; does not apply patches or launch project commands."""
import argparse
import json
import logging
from pathlib import Path
import sqlite3
import sys
import yaml
from pydantic import ValidationError
from .config import load_profile, profile_digest
from .runtime import Runtime, default_runtime
from .store import StateStore

LOG = logging.getLogger("automation")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Local AI Orchestrator — foundation")
    parser.add_argument("--runtime", type=Path, default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="Initialize local runtime and database")
    validate = sub.add_parser("validate-profile", help="Validate profile shape without executing anything")
    validate.add_argument("profile", type=Path)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        if args.command == "validate-profile":
            profile = load_profile(args.profile)
            print(json.dumps({"valid": True, "profile_digest": profile_digest(profile),
                              "execution_available": False}))
        else:
            runtime = Runtime.initialize(args.runtime or default_runtime())
            StateStore(runtime.database).initialize()
            print(json.dumps({"initialized": True, "runtime": str(runtime.root),
                              "execution_available": False}))
        return 0
    except (OSError, ValueError, ValidationError, yaml.YAMLError, sqlite3.Error, RuntimeError, RecursionError) as exc:
        # Never print raw configuration inputs, credentials or YAML snippets.
        LOG.error("Operation failed (%s)", type(exc).__name__)
        return 1
