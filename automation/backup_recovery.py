"""Verify and recover trusted offline checkpoint packages, never resume relocated sessions."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from . import __version__
from .backup_package import FORMAT_VERSION, MAX_MANIFEST, copy_database, file_record, separate
from .backup_plan import DATABASES
from .contracts import RunState
from .demo import _remove_disposable_tree
from .git import Git
from .json_boundary import decode_json_object
from .paths import reject_redirect
from .runtime import RECOVERY_MARKER
from .store import SCHEMA_VERSION, StateStore
from .update_readiness import MAX_SESSIONS, inspect_update, offline_database

def require(condition):
    if not condition:
        raise ValueError("Invalid backup package or checkpoint binding")


def canonical_directory(path):
    path = path.expanduser().absolute()
    reject_redirect(path)
    require(path.is_dir() and path.resolve(strict=True) == path)
    return path


def exact_keys(value, names):
    require(isinstance(value, dict) and set(value) == set(names.split()))


def local_path(value):
    require(isinstance(value, str) and len(value) <= 8192 and "\x00" not in value)
    path = Path(value)
    require(path.is_absolute() and ".." not in path.parts)
    return path


def load_package(source):
    """Validate exact layout, hashes, supported schema and stored session identity."""
    root = canonical_directory(source)
    manifest_path = root / "manifest.json"
    reject_redirect(manifest_path)
    require(manifest_path.is_file() and manifest_path.stat().st_nlink == 1)
    with manifest_path.open("rb") as stream:
        raw = stream.read(MAX_MANIFEST + 1)
    require(len(raw) <= MAX_MANIFEST)
    manifest = decode_json_object(raw)
    exact_keys(manifest, "format_version kind application_version state_schema created_at original_runtime files checkpoints excluded restore_verified")
    require(type(manifest["format_version"]) is int and manifest["format_version"] == FORMAT_VERSION)
    require(manifest["kind"] == "offline_checkpoint_backup"
            and manifest["application_version"] == __version__
            and type(manifest["state_schema"]) is int and manifest["state_schema"] == SCHEMA_VERSION
            and manifest["restore_verified"] is False)
    local_path(manifest["original_runtime"])
    entries, checkpoints = manifest["files"], manifest["checkpoints"]
    require(isinstance(entries, list) and len(entries) <= MAX_SESSIONS + len(DATABASES))
    require(isinstance(checkpoints, list) and len(checkpoints) <= MAX_SESSIONS)
    expected_bundles = {f"checkpoints/{i:05d}.bundle" for i in range(1, len(checkpoints) + 1)}
    records = {}
    for entry in entries:
        exact_keys(entry, "path kind bytes sha256")
        name = entry["path"]
        require(isinstance(name, str) and name not in records)
        require((name in DATABASES and entry["kind"] == "database")
                or (name in expected_bundles and entry["kind"] == "git_bundle"))
        require(type(entry["bytes"]) is int and entry["bytes"] > 0
                and isinstance(entry["sha256"], str)
                and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]))
        records[name] = {key: entry[key] for key in ("bytes", "sha256")}
    require(DATABASES[0] in records and expected_bundles <= records.keys())
    # Only fixed filenames and one level of fixed subdirectories are permitted.
    expected = set(records) | {"manifest.json"}
    folders = {name.split("/")[0] for name in expected if "/" in name}
    actual = set()
    for child in root.iterdir():
        reject_redirect(child)
        if child.name in folders:
            require(child.is_dir() and child.resolve(strict=True) == child)
            for file in child.iterdir():
                reject_redirect(file)
                require(file.is_file())
                actual.add(child.name + "/" + file.name)
        else:
            require(child.is_file())
            actual.add(child.name)
        require(len(actual) <= len(expected))
    require(actual == expected)
    for name, record in records.items():
        require(file_record(root / name) == record)
    require(inspect_update(root, confirmed=True)["metadata_ready"])

    with offline_database(root / DATABASES[0]) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""SELECT session_id,revision,state_json,profile_json
            FROM sessions ORDER BY session_id LIMIT ?""", (MAX_SESSIONS + 1,)).fetchall()
        require(len(rows) == len(checkpoints))
        if db.execute("SELECT 1 FROM verification_evidence LIMIT 1").fetchone():
            require(DATABASES[2] in records)
        for index, (row, item) in enumerate(zip(rows, checkpoints), 1):
            exact_keys(item, "session_id revision repository branch original_commit accepted_commit worktree_released bundle")
            state = RunState.model_validate_json(row["state_json"])
            profile = StateStore._bound_profile(row, row["session_id"])
            origin = local_path(item["repository"])
            require(profile.project.root == item["repository"])
            require(hashlib.sha256(os.fsencode(origin / ".git")).hexdigest()[:32] == state.project_id)
            require(re.fullmatch(r"[0-9a-f]{32}", state.worktree_id))
            require(item["session_id"] == state.session_id and type(item["revision"]) is int
                    and item["revision"] == state.revision
                    and item["branch"] == "automation/" + state.worktree_id
                    and item["original_commit"] == state.original_commit
                    and item["accepted_commit"] == state.last_accepted_commit
                    and item["bundle"] == f"checkpoints/{index:05d}.bundle"
                    and type(item["worktree_released"]) is bool)
            release = db.execute("""SELECT revision,branch,commit_sha,status FROM workspace_releases
                WHERE session_id=?""", (state.session_id,)).fetchone()
            require(item["worktree_released"] == (release is not None))
            if release is not None:
                require(tuple(release) == (state.revision, item["branch"], state.last_accepted_commit, "completed"))
    return root, manifest, records, hashlib.sha256(raw).hexdigest()


def unpack_checkpoint(git, source, item, repository):
    expected = item["accepted_commit"]
    ref = "refs/heads/" + item["branch"]
    fmt = "sha1" if len(expected) == 40 else "sha256"
    repository.mkdir(mode=0o700)
    git.run(repository, "init", "--bare", "--quiet", "--template=", "--object-format=" + fmt)
    require(git.line(repository, "bundle", "list-heads", str(source)) == expected + " " + ref)
    git.run(repository, "bundle", "verify", str(source))
    git.run(repository, "bundle", "unbundle", str(source))
    git.run(repository, "fsck", "--full", "--no-reflogs", expected)
    git.run(repository, "merge-base", "--is-ancestor", item["original_commit"], expected)
    git.run(repository, "update-ref", ref, expected, "0" * len(expected))
    git.run(repository, "symbolic-ref", "HEAD", ref)
    require(git.head(repository) == expected)


def verify_backup(source):
    result = {"backup_verified": False, "live_restore_verified": False, "blockers": []}
    try:
        root, manifest, records, digest = load_package(source)
        scratch = Path(tempfile.mkdtemp(prefix="backup-verify-")).resolve(strict=True)
        try:
            hooks = scratch / "hooks"
            hooks.mkdir()
            git = Git(hooks)
            for index, item in enumerate(manifest["checkpoints"], 1):
                unpack_checkpoint(git, root / item["bundle"], item, scratch / f"{index:05d}.git")
        finally:
            _remove_disposable_tree(scratch)
        require(load_package(root)[3] == digest)
        result.update(backup_verified=True, files=len(records),
                      checkpoints=len(manifest["checkpoints"]), manifest_sha256=digest)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, RecursionError):
        result["blockers"].append("Backup verification failed; preserve and inspect the original package.")
    return result


def recover_backup(source, destination, active_runtime, *, confirmed=False):
    result = {"recovery_created": False, "live_restore_verified": False,
              "resume_supported": False, "destination": None, "blockers": []}
    if confirmed is not True:
        result["blockers"].append("Explicit recovery confirmation required.")
        return result
    try:
        root, manifest, records, digest = load_package(source)
        destination = destination.expanduser().absolute()
        reject_redirect(destination)
        require(destination.parent.resolve(strict=True) == destination.parent)
        for other in (root, active_runtime.expanduser().resolve(),
                      local_path(manifest["original_runtime"]),
                      *(local_path(item["repository"]) for item in manifest["checkpoints"])):
            require(separate(destination, other))
        destination.mkdir(mode=0o700)
        result["destination"] = str(destination)
        evidence = destination / "evidence"
        evidence.mkdir(mode=0o700)
        # Mark both locations before writing any recovered state.
        for folder in (destination, evidence):
            with (folder / RECOVERY_MARKER).open("x", encoding="utf-8") as stream:
                stream.write("Offline recovery evidence only. Do not initialize as runtime.\n")
                stream.flush()
                os.fsync(stream.fileno())
        for name in DATABASES:
            if name in records:
                require(copy_database(root / name, evidence / name) == records[name])
        repositories = destination / "repositories"
        repositories.mkdir(mode=0o700)
        hooks = destination / "empty-hooks"
        hooks.mkdir(mode=0o700)
        git = Git(hooks)
        recovered = []
        for index, item in enumerate(manifest["checkpoints"], 1):
            name = f"{index:05d}.git"
            unpack_checkpoint(git, root / item["bundle"], item, repositories / name)
            recovered.append({"session_id": item["session_id"], "repository": "repositories/" + name,
                              "accepted_commit": item["accepted_commit"], "branch": item["branch"]})
        require(load_package(root)[3] == digest)
        receipt = {"kind": "offline_recovery_evidence", "manifest_sha256": digest,
                   "live_restore_verified": False, "resume_supported": False,
                   "repositories": recovered}
        pending = destination / "recovery.pending"
        with pending.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(receipt, stream, indent=2, ensure_ascii=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        pending.rename(destination / "recovery.json")
        result.update(recovery_created=True, checkpoints=len(recovered))
    except (OSError, ValueError, RuntimeError, sqlite3.Error, RecursionError):
        result["blockers"].append("Recovery failed; preserve partial output and the original backup.")
    return result
