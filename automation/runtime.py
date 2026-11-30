"""Local runtime paths. OS account permissions remain the security boundary."""
import os
from pathlib import Path
from dataclasses import dataclass
from .paths import reject_redirect, validate_db_path


# Reserved maintenance markers. They protect against accidental startup,
# not deliberate removal or relocation of database files.
RECOVERY_MARKER = "RECOVERY_EVIDENCE_ONLY"
OFFLINE_MARKERS = ("manifest.pending", "manifest.json", RECOVERY_MARKER)


def reject_offline_package(root: Path):
    for name in OFFLINE_MARKERS:
        marker = root / name
        try:
            marker.lstat()
        except FileNotFoundError:
            continue
        raise ValueError("Backup or recovery evidence cannot be used as a live runtime")


def default_runtime() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / "LocalAIOrchestrator"


@dataclass(frozen=True)
class Runtime:
    root: Path

    @classmethod
    def initialize(cls, root: Path) -> "Runtime":
        root = root.expanduser().absolute()
        reject_redirect(root)
        root = root.resolve()
        reject_offline_package(root)
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in ("artifacts", "logs", "inbox", "worktrees"):
            path = root / name
            reject_redirect(path)
            if path.resolve() != path:
                raise ValueError("Runtime child redirects outside its expected path")
            path.mkdir(exist_ok=True, mode=0o700)
        db = root / "state.sqlite3"
        validate_db_path(db)
        return cls(root)

    @property
    def database(self) -> Path:
        return self.root / "state.sqlite3"
