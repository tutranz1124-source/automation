"""Trusted-project verification. No sandbox or network-denial guarantee."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
from typing import Callable

from .config import profile_digest
from .execution_logs import ExecutionLogs
from .contracts import ProjectProfile, RunState, VerificationCheck
from .patch_engine import PatchEngine, RecoveryRequired
from .paths import reject_redirect
from .workspace import ManagedWorkspace


class ExecutionBlocked(RuntimeError):
    pass


@dataclass(frozen=True)
class ApprovedCommand:
    name: str
    executable: Path
    executable_digest: str
    arguments: tuple[str, ...]
    required: bool


@dataclass(frozen=True)
class LocalApproval:
    """Created only by a trusted local caller after explicit user consent."""
    session_id: str
    profile_digest: str
    commands: tuple[ApprovedCommand, ...]


def _hash_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def resolve_native_executable(name: str) -> Path:
    """Use only absolute PATH entries; never implicit Windows CWD or PATHEXT."""
    candidate = Path(name)
    if candidate.is_absolute():
        found = candidate
    elif candidate.name == name and "/" not in name and "\\" not in name and ":" not in name:
        dirs = [Path(p) for p in os.get_exec_path() if Path(p).is_absolute()]
        if os.name == "nt":
            found = find_windows_executable(name, dirs)
        else:
            resolved = shutil.which(name, path=os.pathsep.join(map(str, dirs))) if dirs else None
            found = Path(resolved) if resolved else None
        if found is None:
            raise ExecutionBlocked("Approved executable not found")
    else:
        raise ExecutionBlocked("Executable must be absolute or a bare name")
    executable = Path(os.path.abspath(found))
    if os.name == "nt" and executable.suffix.casefold() != ".exe":
        raise ExecutionBlocked("Windows requires a native executable")
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ExecutionBlocked("Executable is unavailable")
    return executable


def find_windows_executable(name: str, directories: list[Path]) -> Path | None:
    """Explicit .exe-only lookup; accepts no batch files, paths or device names."""
    if not name or any(c in name for c in '/\\:') or name.endswith((" ", ".")):
        return None
    if Path(name).suffix and Path(name).suffix.casefold() != ".exe":
        return None
    filename = name if name.casefold().endswith(".exe") else name + ".exe"
    for directory in directories:
        if directory.is_absolute():
            candidate = directory / filename
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate
    return None


def _check_executable_location(executable: Path, forbidden: tuple[Path, ...]) -> None:
    # Check both the invocation path and resolved target; keep venv invocation
    # semantics, but never allow a managed project to supply the executable.
    resolved = executable.resolve(strict=True)
    if any(path.is_relative_to(root) for root in forbidden
           for path in (executable, resolved)):
        raise ExecutionBlocked("Executable inside managed project storage")


def approve_local(profile: ProjectProfile, session_id: str, *, confirmed: bool) -> LocalApproval:
    if confirmed is not True:
        raise ExecutionBlocked("Explicit local approval required")
    _require_supported_policy(profile)
    commands = []
    for command in profile.verification.commands:
        # Never resolve executable from the target workspace or a relative PATH entry.
        # Keep the absolute invocation path (including virtualenv symlinks).
        executable = resolve_native_executable(command.argv[0])
        origin = Path(profile.project.root).resolve(strict=True)
        _check_executable_location(executable, (origin,))
        commands.append(ApprovedCommand(command.name, executable, _hash_file(executable),
                                        tuple(command.argv[1:]), command.required))
    return LocalApproval(session_id, profile_digest(profile), tuple(commands))


def _require_supported_policy(profile: ProjectProfile) -> None:
    if profile.verification.mode != "trusted_project" or profile.security.require_network_denial:
        raise ExecutionBlocked("No supported isolation backend for requested policy")
    if os.name == "nt":
        from .windows_runner import available
        if not available():
            raise ExecutionBlocked("Windows Job Object backend unavailable")
    elif os.name != "posix":
        raise ExecutionBlocked("Process containment backend unavailable on this platform")


@dataclass(frozen=True)
class ProcessResult:
    status: str
    exit_code: int | None
    duration_ms: int
    log: bytes
    truncated: bool
    cleanup_confirmed: bool


def _group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _cleanup_group(proc: subprocess.Popen) -> bool:
    """Check the original group only; detached descendants are not detectable."""
    try:
        if _group_exists(proc.pid):
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        return False
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        return False
    deadline = time.monotonic() + 2
    while _group_exists(proc.pid) and time.monotonic() < deadline:
        time.sleep(0.025)
    return not _group_exists(proc.pid)


def run_trusted_posix(command: ApprovedCommand, cwd: Path, scratch: Path, *,
                      timeout: int, max_bytes: int,
                      cancelled: Callable[[], bool] = lambda: False,
                      input_path: Path | None = None, launch_env: dict[str, str] | None = None) -> ProcessResult:
    if os.name != "posix":
        raise ExecutionBlocked("POSIX backend unavailable")
    if timeout <= 0 or max_bytes <= 0:
        raise ValueError("Invalid execution limits")
    started = time.monotonic()
    if cancelled():
        return ProcessResult("cancelled", None, 0, b"", False, True)
    if _hash_file(command.executable) != command.executable_digest:
        raise ExecutionBlocked("Approved executable changed")
    # No inherited API tokens, proxy variables, Git variables or user HOME.
    env = {
        "PATH": os.pathsep.join(dict.fromkeys([str(command.executable.parent), os.defpath])),
        "HOME": str(scratch), "TMPDIR": str(scratch), "LANG": "C",
        "LC_ALL": "C", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
    }
    if launch_env is not None:
        env = launch_env
    source = input_path.open("rb") if input_path is not None else None
    try:
        proc = subprocess.Popen([str(command.executable), *command.arguments], cwd=cwd,
                                env=env, stdin=source if source is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                start_new_session=True, shell=False)
    finally:
        if source is not None:
            source.close()
    captured = bytearray()
    truncated = False
    status = "fail"
    cleanup = False
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                if cancelled():
                    status = "cancelled"
                    break
                remaining = timeout - (time.monotonic() - started)
                if remaining <= 0:
                    status = "timeout"
                    break
                for key, _ in selector.select(min(0.1, remaining)):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                    else:
                        capacity = max(0, max_bytes - len(captured))
                        captured.extend(chunk[:capacity])
                        truncated |= len(chunk) > capacity
                code = proc.poll()
                if code is not None:
                    # Drain already available pipe data, but never wait indefinitely
                    # for descendants holding the output pipe open.
                    if _group_exists(proc.pid):
                        status = "blocked"
                        break
                    if not selector.get_map():
                        status = "pass" if code == 0 else "fail"
                        break
                if not selector.get_map() and code is None:
                    time.sleep(min(0.025, remaining))
    finally:
        cleanup = _cleanup_group(proc)
        proc.stdout.close()
    if not cleanup:
        status = "fail"
    return ProcessResult(status, proc.returncode, int((time.monotonic()-started)*1000),
                         bytes(captured), truncated, cleanup)


@dataclass(frozen=True)
class VerificationOutcome:
    session_id: str
    iteration: int
    operation_id: str
    profile_digest: str
    tree: str
    status: str
    checks: tuple[VerificationCheck, ...]
    cleanup_confirmed: bool
    candidate_intact: bool

    @property
    def verified_tree(self) -> str | None:
        if self.status == "pass" and self.cleanup_confirmed and self.candidate_intact:
            return self.tree
        return None


class VerificationEngine:
    def __init__(self, patch_engine: PatchEngine, scratch_root: Path, logs: ExecutionLogs | None = None):
        self.patch_engine = patch_engine
        reject_redirect(scratch_root)
        self.scratch_root = scratch_root.resolve(strict=True)
        reject_redirect(self.scratch_root)
        self.logs = logs or ExecutionLogs(self.scratch_root / "execution.sqlite3")

    def _check_approval(self, profile, state, approval, workspace):
        _require_supported_policy(profile)
        if (approval is None or approval.session_id != state.session_id
                or approval.profile_digest != state.profile_digest
                or approval.profile_digest != profile_digest(profile)):
            raise ExecutionBlocked("Missing or stale local approval")
        if len(approval.commands) != len(profile.verification.commands):
            raise ExecutionBlocked("Approved command list changed")
        for approved, configured in zip(approval.commands, profile.verification.commands):
            self._check_command(approved, configured, workspace)
        return approval.commands

    def _check_command(self, approved, configured, workspace):
        # Bind the approved executable to argv[0], not just its arguments and
        # caller-supplied hash. A changed PATH resolution requires fresh approval.
        if (approved.name != configured.name or approved.arguments != tuple(configured.argv[1:])
                or approved.required != configured.required
                or not approved.executable.is_absolute()
                or approved.executable != resolve_native_executable(configured.argv[0])):
            raise ExecutionBlocked("Approved command changed")
        manager = self.patch_engine.manager
        forbidden = (workspace.origin, workspace.path, manager.worktrees, self.scratch_root)
        if manager.runtime_root is not None:
            forbidden += (manager.runtime_root,)
        _check_executable_location(approved.executable, forbidden)
        if _hash_file(approved.executable) != approved.executable_digest:
            raise ExecutionBlocked("Approved executable changed")

    @staticmethod
    def _directory_identity(path):
        reject_redirect(path)
        if not path.is_dir() or path.resolve(strict=True) != path:
            raise RecoveryRequired("Verification scratch is redirected or missing")
        info = path.stat()
        return info.st_dev, info.st_ino

    def _remove_scratch(self, scratch, root_identity, scratch_identity):
        # A trusted command may accidentally rename or redirect scratch.
        # Never remove an unexpected replacement directory.
        if (self._directory_identity(self.scratch_root) != root_identity
                or self._directory_identity(scratch) != scratch_identity):
            raise RecoveryRequired("Verification scratch identity changed")
        shutil.rmtree(scratch)

    def _tree(self, workspace, state, profile, *, staged):
        patch = self.patch_engine
        patch.manager.assert_owned(workspace)
        if (state.state != "VERIFYING" or not state.pending_operation_id
                or state.worktree_id != workspace.lock_token
                or state.original_commit != workspace.original_commit
                or state.profile_digest != profile_digest(profile)
                or Path(profile.project.root).resolve(strict=True) != workspace.origin
                or patch.git.head(workspace.path) != state.last_accepted_commit):
            raise RecoveryRequired("Verification session binding mismatch")
        if staged:
            receipt = patch._bind(workspace, state, profile, "VERIFYING")
            tree = patch._candidate(workspace, receipt, profile.execution.max_patch_bytes)
            if receipt.status != "staged" or tree != receipt.tree:
                raise RecoveryRequired("Candidate tree mismatch")
            return tree
        if not patch.git.clean(workspace.path, include_ignored=True):
            raise RecoveryRequired("Baseline or no-patch workspace is dirty")
        return patch.git.line(workspace.path, "rev-parse", "HEAD^{tree}")

    def verify(self, workspace: ManagedWorkspace, state: RunState, profile: ProjectProfile,
               approval: LocalApproval | None, *, staged: bool = True,
               cancelled: Callable[[], bool] = lambda: False) -> VerificationOutcome:
        tree = self._tree(workspace, state, profile, staged=staged)
        checks = []
        cleanup = True
        intact = True
        stopped = False
        blocked = False
        try:
            commands = self._check_approval(profile, state, approval, workspace)
        except (ExecutionBlocked, OSError):
            commands = ()
            blocked = True
        if not self.scratch_root.is_dir() or any(
            self.scratch_root.is_relative_to(root) or root.is_relative_to(self.scratch_root)
            for root in (workspace.path, workspace.origin)
        ):
            raise ExecutionBlocked("Scratch must be separate from both workspaces")
        root_identity = self._directory_identity(self.scratch_root)
        if commands:
            self.logs.initialize()
        for command, configured in zip(commands, profile.verification.commands):
            if stopped:
                break
            if cancelled():
                stopped = True
                break
            if self._directory_identity(self.scratch_root) != root_identity:
                raise RecoveryRequired("Verification scratch root changed")
            scratch = Path(tempfile.mkdtemp(prefix="verify-", dir=self.scratch_root))
            scratch_identity = self._directory_identity(scratch)
            try:
                # Earlier trusted checks may have changed PATH targets or files.
                # Revalidate immediately before each launch, not just at batch entry.
                try:
                    self._check_command(command, configured, workspace)
                except OSError as exc:
                    raise ExecutionBlocked("Approved executable unavailable") from exc
                runner = run_trusted_posix
                if os.name == "nt":
                    from .windows_runner import run_trusted_windows
                    runner = run_trusted_windows
                result = runner(
                    command, workspace.path, scratch,
                    timeout=profile.execution.command_timeout_seconds,
                    max_bytes=profile.execution.max_log_bytes, cancelled=cancelled)
                if result.cleanup_confirmed:
                    self._remove_scratch(scratch, root_identity, scratch_identity)
            except ExecutionBlocked:
                # No process was started by an ExecutionBlocked runner.
                self._remove_scratch(scratch, root_identity, scratch_identity)
                checks.append(VerificationCheck(name=command.name, status="blocked",
                                                exit_code=None, duration_ms=0,
                                                excerpt="Execution unavailable; inspect locally."))
                blocked = True
                stopped = True
                break
            except Exception as exc:
                # Preserve scratch when setup, I/O or cleanup is uncertain.
                raise RecoveryRequired("Execution outcome or cleanup cannot be verified") from exc
            # Persist raw bytes locally before accepting any outcome.
            try:
                self.logs.record(state, command.name, result, profile.execution.max_log_bytes)
            except Exception as exc:
                raise RecoveryRequired("Verification log could not be persisted") from exc
            # Deliberately omit raw stdout/stderr from outbound reports. Redaction
            # cannot guarantee removal of arbitrary secret values.
            excerpt = "Raw output withheld; available in private local execution logs."
            if result.truncated:
                excerpt += " Capture limit reached."
            checks.append(VerificationCheck(name=command.name, status=result.status,
                                            exit_code=result.exit_code, duration_ms=result.duration_ms,
                                            excerpt=excerpt))
            cleanup = cleanup and result.cleanup_confirmed
            try:
                intact = self._tree(workspace, state, profile, staged=staged) == tree
            except Exception:
                intact = False
            blocked = blocked or result.status == "blocked"
            stopped = not cleanup or not intact or result.status in {"timeout", "cancelled", "blocked"}
        completed = {c.name: c.status for c in checks}
        required_pass = all(completed.get(c.name) == "pass" for c in profile.verification.commands if c.required)
        all_ran = len(checks) == len(profile.verification.commands)
        status = "blocked" if blocked else (
            "pass" if required_pass and all_ran and not stopped and cleanup and intact
            and not any(c.status in {"blocked", "timeout", "cancelled"} for c in checks) else "fail")
        return VerificationOutcome(state.session_id, state.iteration, state.pending_operation_id,
                                   state.profile_digest, tree, status, tuple(checks), cleanup, intact)
