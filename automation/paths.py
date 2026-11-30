"""Conservative portable Git path rules; filesystem checks do not replace isolation."""
from pathlib import Path
import re
import stat

_RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]|CONIN\$|CONOUT\$)(?:\.|$)", re.I)


def relative_path(value: str) -> tuple[str, ...]:
    if not value or len(value) > 1024 or "\\" in value:
        raise ValueError("Invalid portable path")
    parts = tuple(value.split("/"))
    for part in parts:
        if (not part or part in {".", ".."} or part.endswith((" ", "."))
                or part.casefold() == ".git" or _RESERVED.match(part)
                or any(ord(c) < 32 or ord(c) == 127 or c in '<>:"|?*~' for c in part)):
            raise ValueError("Unsafe portable path component")
    return parts


def reject_redirect(path: Path) -> None:
    """Reject links, Windows reparse points and non-directory ancestors."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError("Redirected filesystem path")


def safe_target(root: Path, value: str) -> Path:
    parts = relative_path(value)
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError("Workspace root is not canonical")
    reject_redirect(root)
    cursor = root
    for index, part in enumerate(parts):
        if cursor.exists():
            if not cursor.is_dir():
                raise ValueError("Non-directory ancestor")
            # Block case-fold aliases even on case-sensitive systems.
            if any(item.name.casefold() == part.casefold() and item.name != part
                   for item in cursor.iterdir()):
                raise ValueError("Case-colliding path")
        cursor = cursor / part
        reject_redirect(cursor)
        if cursor.exists() and index == len(parts) - 1 and not cursor.is_file():
            raise ValueError("Target is not a regular file")
        if cursor.exists() and index == len(parts) - 1 and cursor.stat().st_nlink > 1:
            raise ValueError("Hard-linked target")
    if not cursor.resolve().is_relative_to(root):
        raise ValueError("Target escapes workspace")
    return cursor


def check_tree_paths(paths: list[str]) -> None:
    """Check aliases at every level, including directory prefixes."""
    seen: dict[str, str] = {}
    for value in paths:
        parts = relative_path(value)
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            previous = seen.setdefault(prefix.casefold(), prefix)
            if previous != prefix:
                raise ValueError("Case-colliding tree paths")


def validate_db_path(path: Path) -> None:
    """Check database and SQLite sidecars before opening; not a race-proof sandbox."""
    import stat
    path = path.absolute()
    parent = path.parent
    if not parent.is_dir():
        raise ValueError("Database parent must exist")
    # Reject direct parent redirects and redirected ancestors. Canonical
    # runtime paths are expected; do not silently follow a new junction.
    if parent.resolve(strict=True) != parent:
        raise ValueError("Database parent is redirected")
    for name in (path.name, path.name + "-journal", path.name + "-wal", path.name + "-shm"):
        candidate = parent / name
        reject_redirect(candidate)
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Database or sidecar is not a private regular file")
