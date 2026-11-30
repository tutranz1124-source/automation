import os
from pathlib import Path
import sys

import pytest
from automation.contracts import VerificationReport, VerificationCheck
from automation.execution_logs import ExecutionLogs
from automation.feedback import provider_feedback
from automation.verification import ApprovedCommand, ProcessResult, _hash_file
from automation.windows_runner import available, run_trusted_windows
from test_patch_engine import context, receive
from test_workspace import fixture_repo


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object integration")
@pytest.mark.parametrize("script,status", [
    ("print('ok')", "pass"),
    ("raise SystemExit(7)", "fail"),
    ("import time; time.sleep(30)", "timeout"),
    ("print('x'*100000)", "pass"),
])
def test_windows_runner(tmp_path, script, status):
    assert available()
    executable = Path(sys.executable).resolve()
    command = ApprovedCommand("test", executable, _hash_file(executable), ("-c", script), True)
    result = run_trusted_windows(command, tmp_path, tmp_path, timeout=3, max_bytes=1024)
    assert result.status == status
    assert result.cleanup_confirmed
    assert len(result.log) <= 1024
    if "100000" in script:
        assert result.truncated


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object integration")
def test_windows_child_cleanup(tmp_path):
    executable = Path(sys.executable).resolve()
    script = ("import subprocess,sys,time;"
              "subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
              "time.sleep(60)")
    command = ApprovedCommand("test", executable, _hash_file(executable), ("-c", script), True)
    result = run_trusted_windows(command, tmp_path, tmp_path, timeout=3, max_bytes=1024)
    assert result.status == "timeout"
    assert result.cleanup_confirmed


def test_local_logs(context, tmp_path):
    _, _, _, state, _, _ = context
    logs = ExecutionLogs(tmp_path / "execution.sqlite3")
    logs.initialize()
    result = ProcessResult("fail", 1, 12, b"private-output", False, True)
    logs.record(state, "test", result, 1024)
    assert logs.read(state.session_id, state.iteration, state.pending_operation_id, "test") == b"private-output"
    with pytest.raises(ValueError):
        logs.record(state, "other", result, 1)


def test_feedback_excludes_unreviewed_data():
    report = VerificationReport(
        schema_version=1, session_id="s", task_id="t", iteration=1,
        base_commit="a"*40, candidate_digest="b"*64, resulting_commit=None,
        apply_status="pass", verification_status="fail", rollback_status="pass",
        changed_files=["src/private_filename.py"],
        checks=[VerificationCheck(name="private_command", status="fail", exit_code=1,
                                  duration_ms=100, excerpt="private_output")],
        next_action="request_fix", error_summary="private_error")
    output = provider_feedback(report)
    assert "private_" not in output
    assert '"changed_file_count": 1' in output
    assert '"exit_code": 1' in output


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object integration")
def test_windows_final_output_and_stdin(tmp_path):
    executable = Path(sys.executable).absolute()
    source = tmp_path / "input.txt"
    source.write_bytes(b"input-token")
    script = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()+b'|'+b'x'*65536+b'|end')"
    command = ApprovedCommand("test", executable, _hash_file(executable), ("-c", script), True)
    result = run_trusted_windows(command, tmp_path, tmp_path, timeout=10,
                                 max_bytes=100000, input_path=source)
    assert result.status == "pass" and result.cleanup_confirmed
    assert result.log == b"input-token|" + b"x"*65536 + b"|end"


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object integration")
def test_windows_cooperative_cancel(tmp_path):
    import threading
    executable = Path(sys.executable).absolute()
    command = ApprovedCommand("test", executable, _hash_file(executable),
                              ("-c", "import time;time.sleep(60)"), True)
    event = threading.Event()
    timer = threading.Timer(0.5, event.set)
    timer.start()
    try:
        result = run_trusted_windows(command, tmp_path, tmp_path, timeout=10,
                                     max_bytes=1024, cancelled=event.is_set)
    finally:
        timer.cancel()
    assert result.status == "cancelled" and result.cleanup_confirmed


@pytest.mark.skipif(os.name != "nt", reason="Windows native unnamed Job Object")
def test_native_unnamed_job():
    import win32api
    import win32job
    from automation.windows_runner import _create_job

    first = _create_job()
    try:
        second = _create_job()
        try:
            assert first and second and first != second
            for handle in (first, second):
                info = win32job.QueryInformationJobObject(
                    handle, win32job.JobObjectBasicAccountingInformation)
                assert info["ActiveProcesses"] == 0
            # A limit set on one fresh job must not affect the other.
            info = win32job.QueryInformationJobObject(
                first, win32job.JobObjectExtendedLimitInformation)
            info["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(first, win32job.JobObjectExtendedLimitInformation, info)
            other = win32job.QueryInformationJobObject(
                second, win32job.JobObjectExtendedLimitInformation)
            assert not (other["BasicLimitInformation"]["LimitFlags"]
                        & win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
        finally:
            win32api.CloseHandle(second)
    finally:
        win32api.CloseHandle(first)


def test_cleanup_waits_for_process_and_pipe_after_job_zero(monkeypatch):
    from automation import windows_runner as runner
    now = [0.0]
    monkeypatch.setattr(runner.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(runner.time, "sleep", lambda delay: now.__setitem__(0, now[0] + delay))
    assert runner._await_cleanup(lambda: 0, lambda: now[0] >= 0.10,
                                lambda: False, lambda: now[0] >= 0.20, timeout=1)
    assert now[0] >= 0.20


@pytest.mark.parametrize("active,exited,closed", [(1, True, True), (0, False, True), (0, True, False)])
def test_cleanup_fails_closed_if_any_condition_missing(monkeypatch, active, exited, closed):
    from automation import windows_runner as runner
    now = [0.0]
    monkeypatch.setattr(runner.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(runner.time, "sleep", lambda delay: now.__setitem__(0, now[0] + delay))
    assert not runner._await_cleanup(lambda: active, lambda: exited,
                                    lambda: False, lambda: closed, timeout=0.1)
