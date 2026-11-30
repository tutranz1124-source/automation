"""Bounded, non-destructive inventory of private runtime storage."""
import os
from pathlib import Path
import stat
import shutil

from .paths import reject_redirect

MAX_ENTRIES = 20000
MAX_DEPTH = 64
_DIRECTORIES = ("artifacts", "logs", "inbox", "worktrees", "scratch",
                "session-locks", "empty-hooks")
_STATE_FILES = {"state.sqlite3", "state.sqlite3-wal", "state.sqlite3-shm",
                "state.sqlite3-journal"}


def storage_inventory(root: Path, *, max_entries=MAX_ENTRIES):
    if not 1 <= max_entries <= MAX_ENTRIES:
        raise ValueError("Invalid inventory limit")
    root = root.expanduser().absolute()
    reject_redirect(root)
    if not root.is_dir() or root.resolve(strict=True) != root:
        raise ValueError("Expected a canonical existing runtime directory")
    categories = {name: {"bytes": 0, "files": 0, "directories": 0}
                  for name in ("state", *_DIRECTORIES, "other")}
    pending = [(root, None, 0)]
    inspected = skipped = 0
    limit_reached = False
    while pending and not limit_reached:
        folder, category, depth = pending.pop()
        try:
            reject_redirect(folder)
            if folder.resolve(strict=True) != folder:
                skipped += 1
                continue
            with os.scandir(folder) as entries:
                for entry in entries:
                    if inspected >= max_entries:
                        limit_reached = True
                        break
                    inspected += 1
                    key = category
                    if key is None:
                        key = ("state" if entry.name in _STATE_FILES else
                               entry.name if entry.name in _DIRECTORIES else "other")
                    try:
                        # Windows DirEntry.stat may report st_nlink as zero.
                        # Obtain real no-follow metadata before checking link count.
                        info = os.lstat(entry.path) if os.name == "nt" else entry.stat(follow_symlinks=False)
                        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                            skipped += 1
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            categories[key]["directories"] += 1
                            if depth >= MAX_DEPTH:
                                skipped += 1
                            else:
                                pending.append((Path(entry.path), key, depth + 1))
                        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                            categories[key]["bytes"] += info.st_size
                            categories[key]["files"] += 1
                        else:
                            skipped += 1
                    except OSError:
                        skipped += 1
        except (OSError, ValueError):
            skipped += 1
    try:
        free_bytes = shutil.disk_usage(root).free
    except OSError:
        free_bytes = None
    return {"categories": categories, "total_bytes": sum(v["bytes"] for v in categories.values()),
            "entries_inspected": inspected, "skipped_entries": skipped,
            "limit_reached": limit_reached, "complete": not limit_reached and not skipped,
            "volume_free_bytes": free_bytes,
            "measurement": "Logical file sizes, not allocated disk blocks; live files may change during scan.",
            "cleanup_policy": "Inventory only. Release verified terminal worktrees through session maintenance. Retain logs, databases, artifacts and recovery evidence."}
