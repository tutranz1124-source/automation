"""Offline checkpoint backup creation, with no live restore or target mutation."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile

from . import __version__
from .backup_plan import DATABASES, inspect_backup
from .demo import _remove_disposable_tree
from .git import Git
from .paths import reject_redirect
from .runtime import reject_offline_package
from .store import SCHEMA_VERSION
from .update_readiness import fingerprint, offline_database

FORMAT_VERSION = 1
MAX_MANIFEST = 32 * 1024 * 1024
CHUNK = 1024 * 1024


def file_record(path):
    reject_redirect(path)
    before = path.stat()
    if not path.is_file() or before.st_nlink != 1:
        raise ValueError("Expected a private regular backup file")
    digest = hashlib.sha256()
    count = 0
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK):
            count += len(chunk)
            digest.update(chunk)
    after = path.stat()
    if (count != before.st_size or
            (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
        raise ValueError("File changed during hashing")
    return {"bytes": count, "sha256": digest.hexdigest()}


def copy_database(source, target):
    before = fingerprint(source)
    record = file_record(source)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with source.open("rb") as src, target.open("xb") as dst:
        shutil.copyfileobj(src, dst, length=CHUNK)
        dst.flush()
        os.fsync(dst.fileno())
    if fingerprint(source) != before or file_record(target) != record:
        raise ValueError("Database copy mismatch")
    with offline_database(target) as db:
        if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise ValueError("Database copy failed integrity check")
    return record


def create_bundle(git, item, target):
    origin = Path(item["repository"])
    ref = "refs/heads/" + item["branch"]
    expected = item["accepted_commit"]
    if git.line(origin, "rev-parse", "--verify", ref + "^{commit}") != expected:
        raise ValueError("Accepted branch changed")
    git.run(origin, "bundle", "create", str(target), ref)
    if git.line(origin, "bundle", "list-heads", str(target)) != expected + " " + ref:
        raise ValueError("Bundle advertises unexpected refs")
    # Verify and unpack into an empty bare repository. This catches omitted
    # prerequisites and missing objects without trusting the original object DB.
    verification = Path(tempfile.mkdtemp(prefix=".verify-", dir=target.parent))
    try:
        fmt = git.line(origin, "rev-parse", "--show-object-format")
        if fmt not in {"sha1", "sha256"}:
            raise ValueError("Unsupported object format")
        git.run(verification, "init", "--bare", "--quiet", "--template=", "--object-format=" + fmt)
        git.run(verification, "bundle", "verify", str(target))
        git.run(verification, "bundle", "unbundle", str(target))
        git.run(verification, "fsck", "--full", "--no-reflogs", expected)
        git.run(verification, "merge-base", "--is-ancestor", item["original_commit"], expected)
    finally:
        _remove_disposable_tree(verification)
    with target.open("r+b") as stream:
        os.fsync(stream.fileno())
    return file_record(target)


def separate(left, right):
    return not (left == right or left.is_relative_to(right) or right.is_relative_to(left))


def create_checkpoint_backup(root: Path, destination: Path, *, confirmed=False):
    result = {"backup_created": False, "restore_verified": False,
              "process_quiescence_verified": False, "destination": None, "blockers": []}
    if confirmed is not True:
        result["blockers"].append("Stop all runtime and repository writers before confirming.")
        return result
    try:
        root = root.expanduser().absolute()
        destination = destination.expanduser().absolute()
        reject_redirect(root)
        if root.resolve(strict=True) != root:
            raise ValueError("Runtime root is not canonical")
        reject_redirect(destination)
        if (destination.parent.resolve(strict=True) != destination.parent
                or not separate(root, destination)):
            raise ValueError("Backup destination must be separate from runtime")
        reject_offline_package(root)
        before = {name: fingerprint(root / name) for name in DATABASES if (root / name).exists()}
        plan = inspect_backup(root, confirmed=True)
        if not plan["plan_ready"]:
            result["blockers"].extend(plan["blockers"])
            return result
        for item in plan["checkpoints"]:
            if not separate(Path(item["repository"]), destination):
                raise ValueError("Backup destination overlaps a target repository")
        # Exclusive new directory: no overwrite, no deletion on failure.
        destination.mkdir(mode=0o700)
        result["destination"] = str(destination)
        pending = destination / "manifest.pending"
        # Mark incomplete output before any database is copied.
        with pending.open("xb") as stream:
            stream.flush()
            os.fsync(stream.fileno())
        records = []
        for item in plan["databases"]:
            name = item["path"]
            if fingerprint(root / name) != before[name]:
                raise ValueError("Runtime changed before copy")
            record = copy_database(root / name, destination / name)
            records.append({"path": name, "kind": "database", **record})
        checkpoints = []
        if plan["checkpoints"]:
            git = Git(root / "empty-hooks")
            folder = destination / "checkpoints"
            folder.mkdir(mode=0o700)
            for index, item in enumerate(plan["checkpoints"], 1):
                name = f"checkpoints/{index:05d}.bundle"
                record = create_bundle(git, item, destination / name)
                records.append({"path": name, "kind": "git_bundle", **record})
                checkpoints.append({**item, "bundle": name})
        if inspect_backup(root, confirmed=True) != plan:
            raise ValueError("Backup scope changed during capture")
        after = {name: fingerprint(root / name) for name in DATABASES if (root / name).exists()}
        if after != before:
            raise ValueError("Runtime changed during capture")
        for record in records:
            expected = {key: record[key] for key in ("bytes", "sha256")}
            if file_record(destination / record["path"]) != expected:
                raise ValueError("Backup file changed before publication")
            if record["kind"] == "database" and file_record(root / record["path"]) != expected:
                raise ValueError("Source database changed during capture")
        manifest = {"format_version": FORMAT_VERSION, "kind": "offline_checkpoint_backup",
                    "application_version": __version__, "state_schema": SCHEMA_VERSION,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "original_runtime": str(root), "files": records, "checkpoints": checkpoints,
                    "excluded": plan["not_in_checkpoint_scope"],
                    "restore_verified": False}
        data = (json.dumps(manifest, ensure_ascii=True, indent=2) + "\n").encode("utf-8")
        if len(data) > MAX_MANIFEST:
            raise ValueError("Backup manifest exceeds verification limit")
        reject_redirect(pending)
        if not pending.is_file() or pending.stat().st_nlink != 1:
            raise ValueError("Invalid pending manifest")
        with pending.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        pending.rename(destination / "manifest.json")
        result["backup_created"] = True
        result["files"] = len(records)
        result["checkpoints"] = len(checkpoints)
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        result["blockers"].append("Backup could not complete safely; preserve partial output for inspection.")
    return result
