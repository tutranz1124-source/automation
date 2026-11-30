"""Local runtime paths. OS account permissions remain the security boundary."""
import os
from pathlib import Path
from dataclasses import dataclass
from .paths import reject_redirect, validate_db_path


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
