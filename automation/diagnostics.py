"""Fixed local error categories: never expose exception payloads or raw logs."""
from dataclasses import dataclass
import sqlite3

from pydantic import ValidationError
from .artifacts import ArtifactConflict
from .codex_provider import ProviderStopped, ProviderUncertain
from .git import GitError
from .patch_engine import RecoveryRequired
from .session_lock import SessionBusy
from .store import StateConflict
from .verification import ExecutionBlocked
from .workspace import WorkspaceError


@dataclass(frozen=True)
class Diagnostic:
    code: str
    message: str
    status: int

    def text(self):
        return f"[{self.code}] {self.message}"


def diagnose_error(exc: Exception) -> Diagnostic:
    # Specific subclasses first. Do not interpolate str(exc), repr(exc),
    # filenames, command lines, SQL, source content or credentials.
    for kind, code, message, status in (
        (ProviderUncertain, "PROVIDER_UNCERTAIN", "Provider cleanup is unconfirmed. Inspect local processes and provider attempts before acknowledging.", 409),
        (ProviderStopped, "PROVIDER_STOPPED", "Provider operation stopped or was blocked. Inspect provider attempts and local compatibility checks.", 409),
        (SessionBusy, "SESSION_BUSY", "Session is busy or locked. Check the running operation before retrying.", 409),
        (RecoveryRequired, "RECOVERY_REQUIRED", "Operation outcome is unconfirmed. Inspect the session; do not reset or remove locks blindly.", 409),
        (ExecutionBlocked, "EXECUTION_BLOCKED", "Execution policy, executable approval or process containment blocked verification. Review the frozen profile and run doctor.", 409),
        (StateConflict, "STATE_CONFLICT", "Session revision or stored state binding changed. Refresh and inspect before retrying.", 409),
        (ArtifactConflict, "ARTIFACT_CONFLICT", "Patch receipt conflicts with stored evidence. Inspect the session and response identity.", 409),
        (GitError, "GIT_ERROR", "Git operation failed. Check the repository, accepted checkpoint and workspace integrity.", 409),
        (WorkspaceError, "WORKSPACE_ERROR", "Workspace could not be prepared or validated. Check repository path, cleanliness and ownership.", 409),
        (sqlite3.Error, "DATABASE_ERROR", "Local database operation failed. Inspect database availability and session state; retain the runtime.", 500),
        (KeyError, "NOT_FOUND", "Local record not found. Refresh the session list or select an available report.", 404),
        (ValidationError, "INVALID_SCHEMA", "Input does not match the required schema. Check the profile or response format.", 422),
        (ValueError, "INVALID_INPUT", "Operation rejected. Check inputs, patch scope, session state and checkpoint.", 422),
        (RecursionError, "INVALID_INPUT", "Input nesting exceeds the supported limit.", 422),
        (OSError, "LOCAL_IO_ERROR", "Local file or process operation failed. Check permissions and available files before retrying.", 500),
    ):
        if isinstance(exc, kind):
            return Diagnostic(code, message, status)
    return Diagnostic("LOCAL_ERROR", "Local operation failed. Inspect session state before retrying.", 500)
