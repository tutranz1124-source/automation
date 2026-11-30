"""Single local composition root for CLI and future dashboard."""
from pathlib import Path

from .artifacts import ArtifactStore
from .execution_logs import ExecutionLogs
from .git import Git
from .orchestrator import Orchestrator
from .patch_engine import PatchEngine
from .paths import reject_redirect
from .runtime import Runtime
from .store import StateStore
from .verification import VerificationEngine
from .workspace import WorkspaceManager


def _directory(root: Path, name: str) -> Path:
    path = root / name
    reject_redirect(path)
    path.mkdir(exist_ok=True, mode=0o700)
    if path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError("Invalid runtime directory")
    return path


def build_engine(runtime: Runtime) -> Orchestrator:
    hooks = _directory(runtime.root, "empty-hooks")
    scratch = _directory(runtime.root, "scratch")
    locks = _directory(runtime.root, "session-locks")
    manager = WorkspaceManager(Git(hooks), runtime.root / "worktrees", runtime_root=runtime.root)
    receipt_path = runtime.root / "artifacts" / "receipts.sqlite3"
    log_path = runtime.root / "logs" / "execution.sqlite3"
    reject_redirect(receipt_path)
    reject_redirect(log_path)
    artifacts = ArtifactStore(receipt_path)
    verifier = VerificationEngine(PatchEngine(manager, artifacts), scratch, ExecutionLogs(log_path))
    return Orchestrator(StateStore(runtime.database), manager, artifacts, verifier, locks)
