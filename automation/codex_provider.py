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
import re
import shutil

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


class ProviderUncertain(ProviderStopped):
    """Process cleanup is not proven; preserve scratch and block further execution."""


def _runner():
    if os.name == "nt":
        from .windows_runner import run_trusted_windows
        return run_trusted_windows
    if os.name == "posix":
        return run_trusted_posix
    raise ProviderStopped("Provider process containment unavailable")


def _checked_run(command, scratch, *, timeout, cancelled, env, input_path=None):
    runner = _runner()
    try:
        result = runner(command, scratch, scratch, timeout=timeout, max_bytes=64 * 1024,
                        cancelled=cancelled, input_path=input_path, launch_env=env)
    except BaseException as exc:
        raise ProviderUncertain("Provider process outcome uncertain") from exc
    if not result.cleanup_confirmed:
        raise ProviderUncertain("Provider cleanup uncertain")
    if result.status != "pass" or result.exit_code != 0:
        raise ProviderStopped("Provider stopped; no automatic retry")
    return result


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
    # In particular, Windows os.defpath may include a relative "." entry.
    system_dirs = [part for part in os.defpath.split(os.pathsep) if Path(part).is_absolute()]
    if os.name == "nt":
        system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        if not system.is_absolute():
            raise ValueError("Invalid Windows system directory")
        system_dirs = [str(system / "System32"), str(system)]
    env["PATH"] = os.pathsep.join(dict.fromkeys([str(executable.parent), *system_dirs]))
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
        for path in (executable, home, scratch_root):
            reject_redirect(path)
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
        if home == (Path.home() / ".codex").resolve():
            raise ValueError("Use a dedicated Codex home, not the default login directory")
        return cls(executable, _hash_file(executable), home, scratch_root)

    def preflight(self, *, timeout, cancelled=lambda: False):
        """Local capability/authentication probe. Does not prove sandbox efficacy."""
        deadline = time.monotonic() + timeout
        scratch = Path(tempfile.mkdtemp(prefix="codex-check-", dir=self.scratch_root))
        preserve = False
        try:
            env = _environment(self.executable, self.home, scratch)
            def probe(args):
                remaining = min(15, int(deadline - time.monotonic()))
                if remaining < 1 or cancelled():
                    raise ProviderStopped("Preflight timed out or was cancelled")
                result = _checked_run(
                    ApprovedCommand("codex", self.executable, self.executable_digest, tuple(args), True),
                    scratch, timeout=remaining, cancelled=cancelled, env=env)
                if result.truncated:
                    raise ProviderStopped("Preflight output exceeded capture limit")
                return result.log.decode("utf-8", errors="replace")
            version = probe(["--version"])
            match = re.fullmatch(r"\s*codex(?:-cli)?\s+(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]{1,80})?)\s*", version, re.I)
            if not match:
                raise ProviderStopped("Unrecognized Codex version output")
            help_text = probe(["exec", "--help"])
            required = ("--ephemeral", "--ignore-user-config", "--ignore-rules",
                        "--skip-git-repo-check", "--output-schema", "--output-last-message")
            if any(flag not in help_text for flag in required):
                raise ProviderStopped("Installed Codex lacks required flags")
            login = probe(["login", "status"])
            # Refuse unknown/auth-key output. Never print identity or auth output.
            if not re.fullmatch(r"\s*logged in using chatgpt\s*", login, re.I):
                raise ProviderStopped("ChatGPT login not confirmed by supported status output")
            return {"version": match.group(1), "required_flags_present": True,
                    "chatgpt_login_reported": True, "executable_sha256": self.executable_digest,
                    "policy_sha256": hashlib.sha256(json.dumps(
                        codex_arguments(Path("schema.json"), Path("response.json")),
                        ensure_ascii=True).encode("utf-8")).hexdigest()}
        except ProviderUncertain:
            preserve = True
            raise
        finally:
            if not preserve:
                shutil.rmtree(scratch)

    def generate(self, request: ProviderRequest, *, timeout: int,
                 max_patch_bytes: int, cancelled=lambda: False) -> ProviderResult:
        if cancelled():
            raise ProviderStopped("Provider cancelled before launch")
        if hashlib.sha256(request.prompt.encode("utf-8")).hexdigest() != request.prompt_digest:
            raise ValueError("Prompt integrity mismatch")
        scratch = Path(tempfile.mkdtemp(prefix="codex-", dir=self.scratch_root))
        preserve = False
        try:
            schema, output, prompt = (scratch / "schema.json", scratch / "response.json",
                                      scratch / "prompt.txt")
            schema.write_text(json.dumps(response_schema()), encoding="utf-8")
            prompt.write_bytes(request.prompt.encode("utf-8"))
            command = ApprovedCommand("codex", self.executable, self.executable_digest,
                                      codex_arguments(schema, output), True)
            _checked_run(command, scratch, timeout=timeout, cancelled=cancelled,
                         env=_environment(self.executable, self.home, scratch), input_path=prompt)
            if cancelled():
                raise ProviderStopped("Provider cancelled")
            return StructuredJSONCodec().decode(read_regular(output, MAX_BUNDLE_BYTES),
                                                max_patch_bytes)
        except ProviderUncertain:
            preserve = True
            raise
        finally:
            if not preserve:
                shutil.rmtree(scratch)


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
            db.execute("""CREATE TABLE IF NOT EXISTS provider_probe_v1 (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                status TEXT NOT NULL CHECK(status IN ('started','uncertain')))""")

    @staticmethod
    def _assert_no_probe(db):
        if db.execute("SELECT 1 FROM provider_probe_v1 LIMIT 1").fetchone():
            raise ProviderStopped("Unresolved compatibility probe; inspect and acknowledge locally")

    def begin_probe(self):
        with self.store.connection(write=True) as db:
            self._assert_no_probe(db)
            if db.execute("SELECT 1 FROM provider_attempts_v1 WHERE status IN ('started','uncertain') LIMIT 1").fetchone():
                raise ProviderStopped("Unresolved provider attempt; inspect first")
            db.execute("INSERT INTO provider_probe_v1 VALUES (1,'started')")

    def finish_probe(self, *, uncertain=False):
        with self.store.connection(write=True) as db:
            if uncertain:
                result = db.execute("UPDATE provider_probe_v1 SET status='uncertain' WHERE singleton=1 AND status='started'")
            else:
                result = db.execute("DELETE FROM provider_probe_v1 WHERE singleton=1 AND status='started'")
            if result.rowcount != 1:
                raise ProviderStopped("Compatibility probe outcome uncertain")

    def acknowledge_probe(self, *, confirmed):
        if confirmed is not True:
            raise ValueError("Confirm probe and all descendants stopped locally")
        with self.store.connection(write=True) as db:
            result = db.execute("DELETE FROM provider_probe_v1 WHERE singleton=1")
            if result.rowcount != 1:
                raise ProviderStopped("No unresolved compatibility probe")

    def claim(self, request):
        with self.store.connection(write=True) as db:
            self._assert_no_probe(db)
            if db.execute("SELECT 1 FROM provider_attempts_v1 WHERE status IN ('started','uncertain') LIMIT 1").fetchone():
                raise ProviderStopped("Unresolved provider process; inspect before starting another call")
            try:
                db.execute("INSERT INTO provider_attempts_v1 VALUES (?,?,?,?,?)", (
                    request.session_id, request.iteration, request.revision,
                    request.prompt_digest, "started"))
            except sqlite3.IntegrityError as exc:
                raise ProviderStopped("Automatic attempt already exists; inspect and use manual bridge") from exc

    def finish(self, request, status):
        prior = {"ready": "started", "uncertain": "started",
                 "stopped": None, "submitted": "ready"}.get(status)
        if status not in {"ready", "uncertain", "stopped", "submitted"}:
            raise ValueError("Invalid attempt outcome")
        with self.store.connection(write=True) as db:
            result = db.execute("""UPDATE provider_attempts_v1 SET status=? WHERE
                session_id=? AND iteration=? AND revision=? AND prompt_digest=?
                AND (status=? OR (?='stopped' AND status IN ('started','ready')))""",
                (status, request.session_id, request.iteration, request.revision,
                 request.prompt_digest, prior, status))
            if result.rowcount != 1:
                raise ProviderStopped("Provider attempt outcome uncertain")

    def history(self, session_id):
        with self.store.connection() as db:
            return [dict(row) for row in db.execute("""SELECT iteration,revision,prompt_digest,status
                FROM provider_attempts_v1 WHERE session_id=? ORDER BY iteration DESC LIMIT 1000""",
                (session_id,))]

    def acknowledge(self, session_id, iteration, *, confirmed):
        if confirmed is not True:
            raise ValueError("Confirm provider and all descendants stopped locally")
        with self.store.connection(write=True) as db:
            result = db.execute("""UPDATE provider_attempts_v1 SET status='stopped'
                WHERE session_id=? AND iteration=? AND status IN ('started','uncertain')""",
                (session_id, iteration))
            if result.rowcount != 1:
                raise ProviderStopped("No unresolved attempt at this iteration")


def check_provider(store, lock_dir, transport, *, timeout=45):
    """No model call or project context. Guard interrupted local CLI probes."""
    if not 3 <= timeout <= 120:
        raise ValueError("Probe timeout must be 3–120 seconds")
    with session_lock(lock_dir / "codex-provider.guard"):
        ledger = AttemptLedger(store)
        ledger.begin_probe()
        try:
            details = transport.preflight(timeout=timeout)
        except ProviderUncertain:
            ledger.finish_probe(uncertain=True)
            raise
        except ProviderStopped:
            ledger.finish_probe()
            raise
        except BaseException:
            # Preserve the claim on any unexpected error or interruption.
            raise
        ledger.finish_probe()
        return {"preflight_passed": True, **details, "sandbox_verified": False,
                "live_inference_verified": False, "inference_requested": False}


def acknowledge_provider_probe(store, lock_dir, *, confirmed):
    with session_lock(lock_dir / "codex-provider.guard"):
        AttemptLedger(store).acknowledge_probe(confirmed=confirmed)


def assert_provider_idle(store, session_id):
    """Read-only guard; caller holds session lock. No automatic recovery."""
    with store.connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_attempts_v1'").fetchone():
            return
        if db.execute("""SELECT 1 FROM provider_attempts_v1
                WHERE session_id=? AND status IN ('started','uncertain') LIMIT 1""",
                (session_id,)).fetchone():
            raise ProviderStopped("Provider process active or uncertain; inspect attempts")


def _validate_transport_scope(engine, transport, workspace):
    # Check current canonical identities again after preflight. Do not follow
    # a replaced directory or allow a provider home inside private runtime.
    for path in (transport.executable, transport.home, transport.scratch_root):
        reject_redirect(path)
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise ProviderStopped("Provider location changed")
    if not transport.home.is_dir() or not transport.scratch_root.is_dir():
        raise ProviderStopped("Provider directory unavailable")
    if not transport.executable.is_file() or _hash_file(transport.executable) != transport.executable_digest:
        raise ProviderStopped("Provider executable changed")
    _separate(transport.home, transport.scratch_root)
    _separate(transport.home, engine.store.path.parent)
    if transport.scratch_root != engine.verifier.scratch_root:
        raise ProviderStopped("Unexpected provider scratch root")
    for directory in (transport.home, transport.scratch_root):
        for target in (workspace.origin, workspace.path, workspace.common_dir):
            _separate(directory, target)
    if any(transport.executable.is_relative_to(p) for p in
           (workspace.origin, workspace.path, engine.store.path.parent, transport.home)):
        raise ProviderStopped("Provider executable inside private or project storage")


def run_batch(engine, session_id: str, transport, *, include: list[str],
              max_calls: int, approved: bool, approval, cancelled=lambda: False,
              on_iteration=lambda state, report: None, compatibility_confirmed=False,
              expected_revision=None, reviewed_prompt_digest=None, diagnostic_note=""):
    """Bounded synchronous automation; no daemon, no hidden retries."""
    if approved is not True or not 1 <= max_calls <= 10:
        raise ValueError("Explicit provider consent and 1–10 calls required")
    if isinstance(transport, CodexTransport) and compatibility_confirmed is not True:
        raise ProviderStopped("Confirm installed-version permission tests before live inference")
    profile = engine.store.get_profile(session_id)
    ledger = AttemptLedger(engine.store)
    preflight_done = False
    # Separate provider lock avoids simultaneous automatic batches in this runtime.
    # Manual controls may still change the session; revision checks reject stale results.
    with session_lock(engine.lock_dir / "codex-provider.guard"):
        next_revision = expected_revision
        for index in range(max_calls):
            if cancelled():
                break
            state = engine.store.get(session_id)
            if next_revision is not None and state.revision != next_revision:
                raise ProviderStopped("Session changed outside this batch")
            if state.state != "WAITING_FOR_PROVIDER" or state.iteration >= profile.execution.max_iterations:
                break
            request = prepare_request(engine, session_id, include, diagnostic_note if index == 0 else "")
            if next_revision is not None and request.revision != next_revision:
                raise ProviderStopped("Session changed during context preparation")
            if index == 0 and reviewed_prompt_digest is not None and request.prompt_digest != reviewed_prompt_digest:
                raise ProviderStopped("Reviewed prompt changed")
            with engine._exclusive(session_id):
                current = engine.store.get(session_id)
                if current.revision != request.revision or current.profile_digest != request.profile_digest:
                    raise ProviderStopped("Session changed before provider launch")
                workspace = engine._assert_clean_or_recover(current, profile)
                engine.verifier._check_approval(profile, current, approval, workspace)
                if isinstance(transport, CodexTransport):
                    _validate_transport_scope(engine, transport, workspace)
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(current.updated_at)).total_seconds()
                remaining = int(profile.execution.provider_timeout_seconds - max(0, age))
                if remaining < 1:
                    raise ProviderStopped("Provider wait expired")
                if cancelled():
                    break
                ledger.claim(request)
            try:
                if isinstance(transport, CodexTransport) and not preflight_done:
                    started = time.monotonic()
                    transport.preflight(timeout=min(remaining, 45), cancelled=cancelled)
                    remaining -= int(time.monotonic() - started + 1)
                    if remaining < 1:
                        raise ProviderStopped("Provider wait expired during preflight")
                    preflight_done = True
                # Preflight can take tens of seconds. Recheck the exact session
                # binding and current transport before disclosing source.
                with engine._exclusive(session_id):
                    current = engine.store.get(session_id)
                    if (current.state != "WAITING_FOR_PROVIDER" or current.pending_operation_id
                            or current.revision != request.revision
                            or current.profile_digest != request.profile_digest
                            or current.last_accepted_commit != request.base_commit
                            or current.task_id != request.task_id
                            or current.iteration + 1 != request.iteration):
                        raise ProviderStopped("Session changed before inference")
                    workspace = engine._assert_clean_or_recover(current, profile)
                    engine.verifier._check_approval(profile, current, approval, workspace)
                    if isinstance(transport, CodexTransport):
                        _validate_transport_scope(engine, transport, workspace)
                    age = (datetime.now(timezone.utc) - datetime.fromisoformat(current.updated_at)).total_seconds()
                    remaining = min(remaining, int(profile.execution.provider_timeout_seconds - max(0, age)))
                    if remaining < 1 or cancelled():
                        raise ProviderStopped("Provider wait expired or cancelled before inference")
                result = transport.generate(request, timeout=remaining,
                                            max_patch_bytes=profile.execution.max_patch_bytes,
                                            cancelled=cancelled)
                ledger.finish(request, "ready")
                if cancelled():
                    raise ProviderStopped("Cancelled before submission")
                _assert_binding(result.envelope, engine.store.get(session_id))
                state, report = engine.submit(session_id, result.envelope, result.patch, approval,
                                              cancelled=cancelled, expected_revision=request.revision)
            except ProviderUncertain:
                ledger.finish(request, "uncertain")
                raise
            except BaseException:
                ledger.finish(request, "stopped")
                raise
            ledger.finish(request, "submitted")
            next_revision = state.revision
            on_iteration(state, report)
            if (state.state != "WAITING_FOR_PROVIDER" or report.verification_status == "blocked"
                    or any(check.status in {"timeout", "cancelled", "blocked"} for check in report.checks)):
                break
    return engine.store.get(session_id)
