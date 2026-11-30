"""Experimental official Codex CLI transport, with explicit local consent.

No credential parsing, browser automation, API-key fallback, or provider access
to the target workspace is intended. Effective Codex permissions must be tested
on the installed version before using real projects.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from .config import profile_digest
from .manual_bridge import read_regular
from .paths import reject_redirect
from .providers import (
    MAX_BUNDLE_BYTES, ProviderRequest, ProviderResult, StructuredJSONCodec,
    _assert_binding, prepare_request, response_schema,
)
from .session_lock import session_lock
from .verification import ApprovedCommand, _hash_file, run_trusted_posix


class ProviderStopped(RuntimeError):
    pass


def _separate(left: Path, right: Path):
    if left.is_relative_to(right) or right.is_relative_to(left):
        raise ValueError("Provider directories must be separate from target repository")


def _environment(executable: Path, home: Path, scratch: Path) -> dict[str, str]:
    # Inference needs the official CLI's own login, not arbitrary inherited API keys.
    names = ("SystemRoot", "WINDIR", "SystemDrive", "COMSPEC", "ProgramFiles",
             "ProgramFiles(x86)", "ProgramData", "LOCALAPPDATA", "APPDATA",
             "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "HOME", "USER", "LOGNAME")
    env = {name: os.environ[name] for name in names if name in os.environ}
    env["CODEX_HOME"] = str(home)
    env["TEMP"] = env["TMP"] = env["TMPDIR"] = str(scratch)
    env["PATH"] = os.pathsep.join([str(executable.parent), os.defpath])
    env["LANG"] = "C"
    return env


def codex_arguments(schema: Path, output: Path) -> tuple[str, ...]:
    # Explicit named permission profile; no fallback to a permissive sandbox.
    config = [
        'forced_login_method="chatgpt"', 'model_provider="openai"',
        'web_search="disabled"', 'features.shell_tool=false',
        'features.apps=false', 'features.hooks=false', 'features.multi_agent=false',
        'features.goals=false', 'features.memories=false', 'features.fast_mode=false',
        'features.ultrafast_mode=false', 'mcp_servers={}',
        'default_permissions="automation-provider"',
        'permissions.automation-provider.filesystem={":root"="deny",":minimal"="read",":workspace_roots"={"."="read"}}',
        'permissions.automation-provider.network.enabled=false',
    ]
    if os.name == "nt":
        # Explicit selection fails if unavailable instead of falling back.
        config.append('windows.sandbox="mxc"')
    argv = ["--ask-for-approval", "never", "exec", "--ephemeral",
            "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check"]
    for setting in config:
        argv.extend(["-c", setting])
    argv.extend(["--output-schema", str(schema), "--output-last-message", str(output), "-"])
    return tuple(argv)


@dataclass(frozen=True)
class CodexTransport:
    executable: Path
    executable_digest: str
    home: Path
    scratch_root: Path

    @classmethod
    def create(cls, executable: Path, home: Path, scratch_root: Path):
        if not executable.is_absolute() or not home.is_absolute():
            raise ValueError("Specify absolute native Codex executable and dedicated CODEX_HOME")
        executable = executable.resolve(strict=True)
        home = home.resolve(strict=True)
        scratch_root = scratch_root.resolve(strict=True)
        if (not executable.is_file() or not os.access(executable, os.X_OK)
                or (os.name == "nt" and executable.suffix.casefold() != ".exe")
                or not home.is_dir() or not scratch_root.is_dir()):
            raise ValueError("Codex executable or private directory unavailable")
        for path in (executable, home, scratch_root):
            reject_redirect(path)
        _separate(home, scratch_root)
        return cls(executable, _hash_file(executable), home, scratch_root)

    def generate(self, request: ProviderRequest, *, timeout: int,
                 max_patch_bytes: int, cancelled=lambda: False) -> ProviderResult:
        if cancelled():
            raise ProviderStopped("Provider cancelled before launch")
        if hashlib.sha256(request.prompt.encode("utf-8")).hexdigest() != request.prompt_digest:
            raise ValueError("Prompt integrity mismatch")
        with tempfile.TemporaryDirectory(prefix="codex-", dir=self.scratch_root) as directory:
            scratch = Path(directory)
            schema, output, prompt = (scratch / "schema.json", scratch / "response.json",
                                      scratch / "prompt.txt")
            schema.write_text(json.dumps(response_schema()), encoding="utf-8")
            prompt.write_bytes(request.prompt.encode("utf-8"))
            command = ApprovedCommand("codex", self.executable, self.executable_digest,
                                      codex_arguments(schema, output), True)
            if os.name == "nt":
                from .windows_runner import run_trusted_windows
                runner = run_trusted_windows
            elif os.name == "posix":
                runner = run_trusted_posix
            else:
                raise ProviderStopped("Provider process containment unavailable")
            result = runner(command, scratch, scratch, timeout=timeout,
                            max_bytes=64 * 1024, cancelled=cancelled, input_path=prompt,
                            launch_env=_environment(self.executable, self.home, scratch))
            # Codex logs may contain private data. Never print or forward them.
            if not result.cleanup_confirmed or result.status != "pass" or result.exit_code != 0:
                raise ProviderStopped("Codex failed, timed out, or cleanup was uncertain; no automatic retry")
            if cancelled():
                raise ProviderStopped("Provider cancelled")
            return StructuredJSONCodec().decode(read_regular(output, MAX_BUNDLE_BYTES),
                                                max_patch_bytes)


class AttemptLedger:
    """Durable claim before inference. One automatic attempt per session/iteration."""
    def __init__(self, store):
        self.store = store
        with store.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS provider_attempts_v1 (
                session_id TEXT NOT NULL REFERENCES sessions(session_id),
                iteration INTEGER NOT NULL, revision INTEGER NOT NULL,
                prompt_digest TEXT NOT NULL, status TEXT NOT NULL,
                PRIMARY KEY(session_id, iteration))""")

    def claim(self, request):
        with self.store.connection(write=True) as db:
            try:
                db.execute("INSERT INTO provider_attempts_v1 VALUES (?,?,?,?,?)", (
                    request.session_id, request.iteration, request.revision,
                    request.prompt_digest, "started"))
            except sqlite3.IntegrityError as exc:
                raise ProviderStopped("Automatic attempt already exists; inspect and use manual bridge") from exc

    def finish(self, request, status):
        if status not in {"submitted", "stopped"}:
            raise ValueError("Invalid attempt outcome")
        with self.store.connection(write=True) as db:
            result = db.execute("""UPDATE provider_attempts_v1 SET status=? WHERE
                session_id=? AND iteration=? AND revision=? AND prompt_digest=? AND status='started'""",
                (status, request.session_id, request.iteration, request.revision, request.prompt_digest))
            if result.rowcount != 1:
                raise ProviderStopped("Provider attempt outcome uncertain")


def run_batch(engine, session_id: str, transport, *, include: list[str],
              max_calls: int, approved: bool, approval, cancelled=lambda: False,
              on_iteration=lambda state, report: None):
    """Bounded synchronous automation; no daemon, no hidden retries."""
    if approved is not True or not 1 <= max_calls <= 10:
        raise ValueError("Explicit provider consent and 1–10 calls required")
    profile = engine.store.get_profile(session_id)
    ledger = AttemptLedger(engine.store)
    # Separate provider lock avoids simultaneous automatic batches in this runtime.
    # Manual controls may still change the session; revision checks reject stale results.
    with session_lock(engine.lock_dir / "codex-provider.guard"):
        for _ in range(max_calls):
            if cancelled():
                break
            state = engine.store.get(session_id)
            if state.state != "WAITING_FOR_PROVIDER" or state.iteration >= profile.execution.max_iterations:
                break
            request = prepare_request(engine, session_id, include)
            with engine._exclusive(session_id):
                current = engine.store.get(session_id)
                if current.revision != request.revision or current.profile_digest != request.profile_digest:
                    raise ProviderStopped("Session changed before provider launch")
                workspace = engine._assert_clean_or_recover(current, profile)
                engine.verifier._check_approval(profile, current, approval, workspace)
                if isinstance(transport, CodexTransport):
                    for directory in (transport.home, transport.scratch_root):
                        for target in (workspace.origin, workspace.path, workspace.common_dir):
                            _separate(directory, target)
                    if any(transport.executable.is_relative_to(p) for p in (workspace.origin, workspace.path)):
                        raise ValueError("Codex executable cannot be inside target project")
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(current.updated_at)).total_seconds()
                remaining = int(profile.execution.provider_timeout_seconds - max(0, age))
                if remaining < 1:
                    raise ProviderStopped("Provider wait expired")
                ledger.claim(request)
            try:
                result = transport.generate(request, timeout=remaining,
                                            max_patch_bytes=profile.execution.max_patch_bytes,
                                            cancelled=cancelled)
                if cancelled():
                    raise ProviderStopped("Cancelled before submission")
                _assert_binding(result.envelope, engine.store.get(session_id))
                state, report = engine.submit(session_id, result.envelope, result.patch, approval,
                                              cancelled=cancelled, expected_revision=request.revision)
            except BaseException:
                ledger.finish(request, "stopped")
                raise
            ledger.finish(request, "submitted")
            on_iteration(state, report)
            if (state.state != "WAITING_FOR_PROVIDER" or report.verification_status == "blocked"
                    or any(check.status in {"timeout", "cancelled", "blocked"} for check in report.checks)):
                break
    return engine.store.get(session_id)
