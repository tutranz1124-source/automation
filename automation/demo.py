"""Disposable end-to-end smoke test with a deterministic, offline provider.

The only repository and runtime touched are freshly created for this invocation.
No Codex process, credentials, network requests or existing project profiles.
"""
import json
import os
import stat
from pathlib import Path
import shutil
import sys
import tempfile

from .codex_provider import AttemptLedger, run_batch
from .contracts import PatchEnvelope, ProjectProfile
from .providers import StructuredJSONCodec, prepare_request
from .paths import reject_redirect
from .runtime import Runtime
from .services import build_engine


def _require(condition, message):
    if not condition:
        raise RuntimeError(message)


def _profile(origin):
    return ProjectProfile.model_validate({
        "schema_version": 1,
        "project": {"name": "Disposable demo", "root": str(origin), "allowed_paths": ["src/"]},
        "workspace": {"strategy": "git_worktree", "require_clean_origin": True,
                      "auto_push": False, "auto_merge": False},
        "execution": {"max_iterations": 3, "max_consecutive_failures": 2,
                      "max_system_retries": 1, "provider_timeout_seconds": 120,
                      "command_timeout_seconds": 20, "max_patch_bytes": 65536,
                      "max_log_bytes": 4096, "auto_rollback": True},
        "verification": {"mode": "trusted_project", "commands": [
            {"name": "demo_check", "argv": [str(Path(sys.executable).absolute()), "-c",
             "from pathlib import Path; import sys; "
             "sys.exit(0 if Path('src/a.txt').read_bytes() in "
             "(b'original\\n', b'candidate\\n', b'final\\n') else 1)"],
             "required": True}]},
        "security": {"require_network_denial": False, "redact_secrets": True,
                     "protected_paths": [".git", ".env", ".env.*", "*.pem", "*.key"]},
        "provider": {"type": "manual_bridge"},
    })


class _FixtureTransport:
    """Only produces three fixed textual diffs. Exercises the real bundle codec."""
    steps = (("original", "candidate", "CONTINUE"),
             ("candidate", "bad", "CONTINUE"),
             ("candidate", "final", "DONE"))

    def __init__(self):
        self.calls = 0

    def generate(self, request, *, timeout, max_patch_bytes, cancelled):
        _require(not cancelled() and timeout > 0, "Unexpected cancellation or timeout")
        _require(self.calls < len(self.steps), "Unexpected provider call")
        before, after, decision = self.steps[self.calls]
        context = json.loads(request.prompt.split("\n\n", 1)[1])
        _require(request.iteration == self.calls + 1, "Unexpected request iteration")
        _require(context["selected_source_files"]["src/a.txt"] == before + "\n",
                 "Context did not reflect the last accepted checkpoint")
        self.calls += 1
        envelope = PatchEnvelope(
            schema_version=1, session_id=request.session_id, task_id=request.task_id,
            iteration=request.iteration, base_commit=request.base_commit,
            decision=decision, summary="Deterministic demo fixture",
            artifact_type="unified_diff", artifact_reference="change.patch",
            expected_files=["src/a.txt"])
        patch = ("diff --git a/src/a.txt b/src/a.txt\n"
                 "--- a/src/a.txt\n+++ b/src/a.txt\n@@ -1 +1 @@\n"
                 f"-{before}\n+{after}\n")
        payload = json.dumps({"envelope": envelope.model_dump(mode="json"), "patch": patch}).encode("utf-8")
        return StructuredJSONCodec().decode(payload, max_patch_bytes)


def _remove_disposable_tree(root):
    """Windows Git loose objects may be read-only; never alter external files."""
    reject_redirect(root)

    def remove_readonly(function, name, error):
        exc = error[1]
        path = Path(name)
        if (os.name != "nt" or not isinstance(exc, PermissionError)
                or function not in (os.unlink, os.remove)
                or not path.is_relative_to(root) or not path.resolve(strict=True).is_relative_to(root)):
            raise exc
        for ancestor in (path, *path.parents):
            reject_redirect(ancestor)
            if ancestor == root:
                break
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY):
            raise exc
        path.chmod(stat.S_IREAD | stat.S_IWRITE)
        function(name)

    shutil.rmtree(root, onerror=remove_readonly)


def run_demo(*, keep=False):
    root = Path(tempfile.mkdtemp(prefix="automation-demo-")).resolve(strict=True)
    output = {"passed": False, "provider": "deterministic_fixture", "provider_calls": 0,
              "live_provider_verified": False, "sandbox_verified": False, "checks": {},
              "iterations": [], "retained_directory": str(root)}
    stage = "setup"
    try:
        origin = root / "origin"
        origin.mkdir()
        runtime = Runtime.initialize(root / "runtime")
        engine = build_engine(runtime)
        git = engine.manager.git
        git.run(origin, "init", "--quiet", "--template=")
        git.run(origin, "config", "--local", "user.name", "Automation Demo")
        git.run(origin, "config", "--local", "user.email", "demo@localhost.invalid")
        git.run(origin, "config", "--local", "core.autocrlf", "false")
        (origin / "src").mkdir()
        source = origin / "src" / "a.txt"
        source.write_bytes(b"original\n")
        git.run(origin, "add", "--", "src/a.txt")
        git.run(origin, "commit", "--quiet", "-m", "Demo baseline")
        baseline = git.head(origin)

        stage = "baseline"
        state = engine.start(_profile(origin), confirmed=True, task_text="Run the fixed three-step fixture.")
        session = state.session_id
        workspace = engine.manager.worktrees / state.worktree_id
        output["session_id"] = session
        _require(state.state == "WAITING_FOR_PROVIDER", "Baseline did not pass")
        output["checks"]["baseline"] = True

        stage = "pause_resume_reopen"
        paused = engine.pause(session)
        _require(paused.state == "PAUSED", "Pause failed")
        # Reopen the real SQLite-backed services before the provider batch.
        engine = build_engine(Runtime.initialize(runtime.root))
        state = engine.resume(session)
        _require(state.state == "WAITING_FOR_PROVIDER" and state.revision > paused.revision,
                 "Resume failed")
        output["checks"]["pause_resume_reopen"] = True

        stage = "three_iteration_batch"
        approval = engine.approve(session, confirmed=True)
        preview = prepare_request(engine, session, ["src/a.txt"])
        transport = _FixtureTransport()
        accepted = baseline

        def finished(current, report):
            nonlocal accepted
            i = current.iteration
            _require(i == len(output["iterations"]) + 1, "Unexpected iteration")
            expected = (("pass", "not_needed", "request_next", b"candidate\n"),
                        ("fail", "pass", "request_fix", b"candidate\n"),
                        ("pass", "not_needed", "review_complete", b"final\n"))[i - 1]
            _require((report.verification_status, report.rollback_status, report.next_action)
                     == expected[:3], "Unexpected verification or rollback outcome")
            _require((workspace / "src/a.txt").read_bytes() == expected[3],
                     "Unexpected managed file content")
            _require(engine.manager.git.clean(workspace, include_ignored=True),
                     "Managed worktree not clean")
            _require(engine.manager.git.head(workspace) == current.last_accepted_commit,
                     "Managed HEAD and session disagree")
            if i == 2:
                _require(current.last_accepted_commit == accepted and current.consecutive_failures == 1,
                         "Failed iteration advanced checkpoint")
            else:
                _require(current.last_accepted_commit != accepted and current.consecutive_failures == 0,
                         "Successful iteration did not advance checkpoint")
                accepted = current.last_accepted_commit
            _require(engine.store.get_report(session, i) == report, "Report persistence mismatch")
            _require(git.head(origin) == baseline and git.clean(origin, include_ignored=True)
                     and source.read_bytes() == b"original\n", "Original repository changed")
            output["iterations"].append({"iteration": i, "verification": report.verification_status,
                                         "rollback": report.rollback_status, "next_action": report.next_action})

        state = run_batch(engine, session, transport, include=["src/a.txt"], max_calls=3,
                          approved=True, approval=approval, on_iteration=finished,
                          expected_revision=preview.revision, reviewed_prompt_digest=preview.prompt_digest)
        output["provider_calls"] = transport.calls
        _require(state.state == "COMPLETED" and state.iteration == 3 and transport.calls == 3,
                 "Batch did not complete exactly three iterations")
        _require([a["status"] for a in AttemptLedger(engine.store).history(session)]
                 == ["submitted"] * 3, "Provider attempt history mismatch")
        output["checks"]["three_iteration_batch"] = True
        output["checks"]["rollback"] = True
        output["checks"]["original_preserved"] = True

        stage = "durable_release"
        branch = engine.release(session, confirmed=True)
        _require(not workspace.exists(), "Worktree still exists")
        _require(engine.store.get_release(session)["status"] == "completed", "Release receipt missing")
        _require(engine.release(session, confirmed=True) == branch, "Release not idempotent")
        _require(git.line(origin, "rev-parse", "--verify", "refs/heads/" + branch) == accepted,
                 "Accepted branch not retained")
        _require(git.head(origin) == baseline and git.clean(origin, include_ignored=True)
                 and source.read_bytes() == b"original\n", "Original repository changed during release")
        output["checks"]["durable_release"] = True
        stage = "cleanup"
        if not keep:
            _remove_disposable_tree(root)
            output["retained_directory"] = None
        output["passed"] = True
    except Exception as exc:
        # Leave any interrupted fixture untouched for investigation. No raw logs.
        output["failed_stage"] = stage
        output["error_type"] = type(exc).__name__
        if isinstance(exc, OSError):
            output["error_code"] = getattr(exc, "winerror", None) or exc.errno
    return output
