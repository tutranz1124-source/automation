import os
from pathlib import Path
import sys
import threading
import time

import pytest

from automation.config import profile_digest
from automation.contracts import ProjectProfile
from automation.verification import (
    ApprovedCommand, ExecutionBlocked, VerificationEngine, approve_local,
    run_trusted_posix, _hash_file,
)
from test_patch_engine import context, receive
from test_workspace import fixture_repo


def trusted(profile, script):
    raw = profile.model_dump()
    raw["verification"] = {"mode": "trusted_project", "commands": [
        {"name": "test", "argv": [sys.executable, "-c", script], "required": True}
    ]}
    raw["security"]["require_network_denial"] = False
    return ProjectProfile.model_validate(raw)


def test_default_blocked(context, tmp_path):
    _, workspace, profile, state, _, patch = context
    receive(context)
    patch.apply(workspace, state, profile)
    verify_state = state.model_copy(update={"state": "VERIFYING", "pending_operation_id": "verify1"})
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    outcome = VerificationEngine(patch, scratch).verify(workspace, verify_state, profile, None)
    assert outcome.status == "blocked"
    assert outcome.verified_tree is None
    with pytest.raises(ExecutionBlocked):
        approve_local(profile, state.session_id, confirmed=True)


@pytest.mark.skipif(os.name != "posix", reason="P3-A POSIX backend only")
@pytest.mark.parametrize("script,expected", [
    ("print('ok')", "pass"),
    ("raise SystemExit(7)", "fail"),
    ("import time; time.sleep(10)", "timeout"),
    ("print('x'*100000)", "pass"),
])
def test_runner(tmp_path, script, expected):
    executable = Path(sys.executable).resolve()
    approved = ApprovedCommand("test", executable, _hash_file(executable), ("-c", script), True)
    result = run_trusted_posix(approved, tmp_path, tmp_path, timeout=1, max_bytes=1024)
    assert result.status == expected
    assert result.cleanup_confirmed
    assert len(result.log) <= 1024
    if "100000" in script:
        assert result.truncated


@pytest.mark.skipif(os.name != "posix", reason="P3-A POSIX backend only")
def test_runner_cancel(tmp_path):
    executable = Path(sys.executable).resolve()
    approved = ApprovedCommand("test", executable, _hash_file(executable),
                               ("-c", "import time; time.sleep(10)"), True)
    event = threading.Event()
    timer = threading.Timer(0.2, event.set)
    timer.start()
    try:
        result = run_trusted_posix(approved, tmp_path, tmp_path, timeout=5, max_bytes=100,
                                   cancelled=event.is_set)
    finally:
        timer.cancel()
    assert result.status == "cancelled"
    assert result.cleanup_confirmed


@pytest.mark.skipif(os.name != "posix", reason="P3-A POSIX backend only")
def test_candidate_verification(context, tmp_path):
    _, workspace, profile, state, _, patch = context
    profile = trusted(profile, "from pathlib import Path; assert Path('src/a.txt').read_text().strip() == 'candidate'")
    state = state.model_copy(update={"profile_digest": profile_digest(profile)})
    receive(context)
    receipt = patch.apply(workspace, state, profile)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with pytest.raises(ExecutionBlocked):
        approve_local(profile, state.session_id, confirmed=False)
    approval = approve_local(profile, state.session_id, confirmed=True)
    verify_state = state.model_copy(update={"state": "VERIFYING", "pending_operation_id": "verify1"})
    outcome = VerificationEngine(patch, scratch).verify(workspace, verify_state, profile, approval)
    assert outcome.verified_tree == receipt.tree
    assert outcome.checks[0].status == "pass"


@pytest.mark.skipif(os.name != "posix", reason="P3-A POSIX backend only")
def test_candidate_mutation_blocks_acceptance(context, tmp_path):
    _, workspace, profile, state, _, patch = context
    profile = trusted(profile, "from pathlib import Path; Path('src/a.txt').write_text('unexpected')")
    state = state.model_copy(update={"profile_digest": profile_digest(profile)})
    receive(context)
    patch.apply(workspace, state, profile)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    approval = approve_local(profile, state.session_id, confirmed=True)
    verify_state = state.model_copy(update={"state": "VERIFYING", "pending_operation_id": "verify1"})
    outcome = VerificationEngine(patch, scratch).verify(workspace, verify_state, profile, approval)
    assert outcome.verified_tree is None
    assert not outcome.candidate_intact
    assert (workspace.path / "src/a.txt").read_text() == "unexpected"


@pytest.mark.skipif(os.name != "posix", reason="POSIX venv interpreter symlink")
def test_approval_preserves_virtualenv(context, tmp_path):
    import venv
    _, workspace, profile, state, _, _ = context
    directory = tmp_path / "isolated-venv"
    venv.EnvBuilder(with_pip=False, symlinks=True).create(directory)
    exe = directory / "bin" / "python"
    raw = trusted(profile, "import sys; print(sys.prefix)").model_dump()
    raw["verification"]["commands"][0]["argv"][0] = str(exe)
    profile = ProjectProfile.model_validate(raw)
    approval = approve_local(profile, state.session_id, confirmed=True)
    assert approval.commands[0].executable == exe
    scratch = tmp_path / "venv-scratch"
    scratch.mkdir()
    result = run_trusted_posix(approval.commands[0], workspace.path, scratch,
                               timeout=10, max_bytes=1024)
    assert result.status == "pass"
    assert result.log.decode().strip() == str(directory)


def test_approval_rejects_substituted_executable(context, tmp_path):
    from dataclasses import replace
    import shutil
    _, workspace, profile, state, _, patch = context
    profile = trusted(profile, "print('ok')")
    state = state.model_copy(update={"profile_digest": profile_digest(profile)})
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    verifier = VerificationEngine(patch, scratch)
    approval = approve_local(profile, state.session_id, confirmed=True)
    alternate = tmp_path / ("alternate.exe" if os.name == "nt" else "alternate")
    shutil.copy2(sys.executable, alternate)
    command = replace(approval.commands[0], executable=alternate,
                      executable_digest=_hash_file(alternate))
    with pytest.raises(ExecutionBlocked, match="Approved command changed"):
        verifier._check_approval(profile, state, replace(approval, commands=(command,)), workspace)
    assert verifier._check_approval(profile, state, approval, workspace) == approval.commands


def test_other_managed_worktree_executable_is_blocked(context, tmp_path):
    import shutil
    _, workspace, profile, state, _, patch = context
    other = patch.manager.worktrees / "unrelated"
    other.mkdir()
    exe = other / ("fixture.exe" if os.name == "nt" else "fixture")
    shutil.copy2(sys.executable, exe)
    raw = trusted(profile, "print('ok')").model_dump()
    raw["verification"]["commands"][0]["argv"][0] = str(exe)
    profile = ProjectProfile.model_validate(raw)
    state = state.model_copy(update={"profile_digest": profile_digest(profile)})
    approval = approve_local(profile, state.session_id, confirmed=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with pytest.raises(ExecutionBlocked, match="inside managed project storage"):
        VerificationEngine(patch, scratch)._check_approval(profile, state, approval, workspace)


def test_approval_rejects_changed_bare_name_resolution(context, tmp_path, monkeypatch):
    from automation import verification
    _, workspace, profile, state, _, patch = context
    raw = trusted(profile, "print('ok')").model_dump()
    raw["verification"]["commands"][0]["argv"][0] = "fixture-python"
    profile = ProjectProfile.model_validate(raw)
    state = state.model_copy(update={"profile_digest": profile_digest(profile)})
    monkeypatch.setattr(verification, "resolve_native_executable", lambda name: Path(sys.executable))
    approval = approve_local(profile, state.session_id, confirmed=True)
    monkeypatch.setattr(verification, "resolve_native_executable", lambda name: tmp_path / "different")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with pytest.raises(ExecutionBlocked, match="Approved command changed"):
        VerificationEngine(patch, scratch)._check_approval(profile, state, approval, workspace)


def test_replaced_scratch_directory_is_preserved(context, tmp_path):
    from automation.patch_engine import RecoveryRequired
    _, _, _, _, _, patch = context
    root = tmp_path / "scratch"
    root.mkdir()
    verifier = VerificationEngine(patch, root)
    scratch = root / "verify-fixture"
    scratch.mkdir()
    root_id = verifier._directory_identity(root)
    scratch_id = verifier._directory_identity(scratch)
    scratch.rename(root / "original")
    scratch.mkdir()
    (scratch / "keep.txt").write_text("preserve")
    with pytest.raises(RecoveryRequired, match="identity changed"):
        verifier._remove_scratch(scratch, root_id, scratch_id)
    assert (scratch / "keep.txt").read_text() == "preserve"
    assert (root / "original").is_dir()


def test_redirected_session_lock_parent(tmp_path):
    from automation.session_lock import session_lock
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "redirected"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ValueError):
        with session_lock(link / "session.guard"):
            pytest.fail("Redirected lock acquired")
    assert not (target / "session.guard").exists()
