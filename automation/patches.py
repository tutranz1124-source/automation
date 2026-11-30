"""Restricted textual unified diffs. No execution of provider instructions."""
from dataclasses import dataclass
from fnmatch import fnmatchcase
import re
from .paths import relative_path, check_tree_paths, safe_target

_HEADER = re.compile(r"diff --git a/([A-Za-z0-9_./@+-]+) b/([A-Za-z0-9_./@+-]+)")
_INDEX = re.compile(r"index [0-9a-f]{4,64}\.\.[0-9a-f]{4,64}(?: 100(?:644|755))?")
_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?")
_PROTECTED = {
    ".git", ".gitattributes", ".gitignore", ".gitmodules", ".env", ".npmrc",
    ".pypirc", ".netrc", "package.json", "package-lock.json", "pnpm-lock.yaml",
    "yarn.lock", "pyproject.toml", "setup.py", "setup.cfg", "pytest.ini",
    "tox.ini", "conftest.py", "makefile", "dockerfile", "pipfile", "uv.lock",
    "requirements.txt", "requirements-dev.txt", "credentials.json",
}
_PROTECTED_DIRS = {".github", ".ssh", ".aws", ".azure", ".gnupg", ".vscode"}
_SCRIPT_EXTENSIONS = (".ps1", ".bat", ".cmd", ".sh", ".exe", ".dll", ".msi",
                      ".com", ".vbs", ".wsf", ".jar", ".so", ".dylib")


@dataclass(frozen=True)
class Change:
    path: str
    kind: str  # A, M, D


def validate_scope(path: str, allowed: list[str], protected: list[str]) -> None:
    parts = relative_path(path)
    low = tuple(p.casefold() for p in parts)
    if (any(p in _PROTECTED or p in _PROTECTED_DIRS or p.startswith(".env.")
            or p.endswith((".pem", ".key", ".pfx", ".p12")) for p in low)
            or low[-1].endswith(_SCRIPT_EXTENSIONS)
            or low[-1].startswith(("requirements-", "dockerfile."))):
        raise ValueError("Protected path")
    for pattern in protected:
        if any(fnmatchcase(p, pattern.casefold()) for p in low) or fnmatchcase(path.casefold(), pattern.casefold()):
            raise ValueError("Protected profile path")
    matched = False
    for scope in allowed:
        prefix = relative_path(scope.rstrip("/"))
        if parts == prefix or (scope.endswith("/") and parts[:len(prefix)] == prefix):
            matched = True
    if not matched:
        raise ValueError("Path outside approved scope")


def parse_patch(data: bytes, max_bytes: int) -> tuple[Change, ...]:
    """Accept Git-style UTF-8 LF text diffs with regular-file add/modify/delete only."""
    if not data or len(data) > max_bytes or b"\0" in data or b"\r" in data or not data.endswith(b"\n"):
        raise ValueError("Invalid patch bytes or size")
    lines = data.decode("utf-8", errors="strict").split("\n")[:-1]
    i = 0
    changes = []
    while i < len(lines):
        header = _HEADER.fullmatch(lines[i])
        if not header or header[1] != header[2]:
            raise ValueError("Unsupported diff header or rename")
        path = header[1]
        relative_path(path)
        i += 1
        kind = "M"
        if i < len(lines) and lines[i] in {"new file mode 100644", "deleted file mode 100644"}:
            kind = "A" if lines[i].startswith("new") else "D"
            i += 1
        if i < len(lines) and _INDEX.fullmatch(lines[i]):
            i += 1
        old = "/dev/null" if kind == "A" else "a/" + path
        new = "/dev/null" if kind == "D" else "b/" + path
        if lines[i:i+2] != ["--- " + old, "+++ " + new]:
            raise ValueError("Unsupported patch metadata or mismatched paths")
        i += 2
        count = 0
        while i < len(lines) and lines[i].startswith("@@ "):
            match = _HUNK.fullmatch(lines[i])
            if not match:
                raise ValueError("Malformed hunk header")
            before = int(match[2] if match[2] is not None else "1")
            after = int(match[4] if match[4] is not None else "1")
            if before + after == 0:
                raise ValueError("Empty hunk")
            i += 1
            count += 1
            while before or after:
                if i >= len(lines):
                    raise ValueError("Truncated hunk")
                line = lines[i]
                if not line or line[0] not in " +-":
                    raise ValueError("Invalid hunk line")
                before -= int(line[0] in " -")
                after -= int(line[0] in " +")
                if before < 0 or after < 0:
                    raise ValueError("Hunk count mismatch")
                i += 1
                if i < len(lines) and lines[i] == r"\ No newline at end of file":
                    i += 1
        if not count:
            raise ValueError("No text hunks")
        changes.append(Change(path, kind))
        if len(changes) > 1024:
            raise ValueError("Too many changed files")
    paths = [c.path for c in changes]
    check_tree_paths(paths)
    if len(set(paths)) != len(paths):
        raise ValueError("Duplicate patch path")
    return tuple(changes)


def validate_changes(root, changes, allowed, protected):
    for change in changes:
        validate_scope(change.path, allowed, protected)
        target = safe_target(root, change.path)
        if (change.kind == "A") == target.exists():
            raise ValueError("Patch target existence mismatch")
