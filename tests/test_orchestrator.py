"""Disposable repository integration checks for the synchronous controller."""
import os
from pathlib import Path
import sys

import pytest
from automation.artifacts import ArtifactStore
from automation.config import load_profile
from automation.contracts import PatchEnvelope, ProjectProfile
from automation.orchestrator import Orchestrator, SessionBusy
from automation.patch_engine import PatchEngine
from automation.store import StateStore
from automation.verification import VerificationEngine, ExecutionBlocked
from test_workspace import fixture_repo, git

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX orchestration fixture; Windows tests pending")


@pytest.fixture
def controller(tmp_path, fixture_repo):
    root, manager = fixture_repo
    raw = load_profile(Path(__file__).resolve().parents[1] / "config/example.yaml").model_dump()
    raw["project"]["root"] = str(root)
    raw["security"]["require_network_denial"] = False
    raw["verification"] = {"mode": "trusted_project", "commands": [{
        "name": "test", "argv": [sys.executable, "-c",
        "from pathlib import Path; assert Path('src/a.txt').read_text().strip() != 'bad'"],
        "required": True}]}
    profile = ProjectProfile.model_validate(raw)
    store = StateStore(tmp_path / "state.sqlite3")
    artifacts = ArtifactStore(tmp_path / "receipts.sqlite3")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    verifier = VerificationEngine(PatchEngine(manager, artifacts), scratch)
    return root, Orchestrator(store, manager, artifacts, verifier, tmp_path / "locks"), profile


def response(state, before=None, after=None, decision="CONTINUE"):
    none = before is None
    envelope = PatchEnvelope(
        schema_version=1, session_id=state.session_id, task_id=state.task_id,
        iteration=state.iteration+1, base_commit=state.last_accepted_commit,
        decision=decision, summary="Fixture", artifact_type="none" if none else "unified_diff",
        artifact_reference=None if none else "change.patch",
        expected_files=[] if none else ["src/a.txt"])
    data = None if none else (
        "diff --git a/src/a.txt b/src/a.txt\n--- a/src/a.txt\n+++ b/src/a.txt\n"
        f"@@ -1 +1 @@\n-{before}\n+{after}\n").encode()
    return envelope, data


def test_three_iterations(controller):
    root, engine, profile = controller
    base = git(root, "rev-parse", "HEAD")
    state = engine.start(profile, confirmed=True)
    assert state.state == "WAITING_FOR_PROVIDER"
    approval = engine.approve(state.session_id, confirmed=True)
    state, first = engine.submit(state.session_id, *response(state, "original", "candidate"), approval)
    assert first.next_action == "request_next"
    accepted = state.last_accepted_commit
    state, failed = engine.submit(state.session_id, *response(state, "candidate", "bad"), approval)
    assert failed.rollback_status == "pass"
    assert state.last_accepted_commit == accepted
    assert state.consecutive_failures == 1
    state, done = engine.submit(state.session_id, *response(state, "candidate", "final", "DONE"), approval)
    assert state.state == "COMPLETED"
    assert done.next_action == "review_complete"
    assert state.consecutive_failures == 0
    assert engine.store.get_report(state.session_id, 2) == failed
    assert git(root, "rev-parse", "HEAD") == base
    assert (root / "src/a.txt").read_text() == "original\n"


def test_no_patch_done_reverifies(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)
    state, report = engine.submit(state.session_id, *response(state, decision="DONE"), approval)
    assert state.state == "COMPLETED"
    assert report.apply_status == "not_run"
    assert report.verification_status == "pass"
    assert report.resulting_commit == state.original_commit


def test_iteration_limit(controller):
    _, engine, profile = controller
    raw = profile.model_dump()
    raw["execution"]["max_iterations"] = 1
    state = engine.start(ProjectProfile.model_validate(raw), confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)
    state, report = engine.submit(state.session_id, *response(state, "original", "next"), approval)
    assert state.state == "FAILED"
    assert report.next_action == "stop"


def test_stale_response_and_lock(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)
    envelope, data = response(state, "original", "next")
    with engine._exclusive(state.session_id), pytest.raises(SessionBusy):
        engine.submit(state.session_id, envelope, data, approval)
    with pytest.raises(ValueError):
        engine.submit(state.session_id, envelope.model_copy(update={"base_commit": "b"*40}), data, approval)
    assert engine.store.get(state.session_id) == state


def test_explicit_approval(controller):
    _, engine, profile = controller
    with pytest.raises(ExecutionBlocked):
        engine.start(profile, confirmed=False)


def test_expected_revision_rejected_after_pause_resume(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)
    envelope, data = response(state, "original", "next")
    engine.pause(state.session_id)
    resumed = engine.resume(state.session_id)
    assert resumed.revision > state.revision
    with pytest.raises(ValueError, match="revision changed"):
        engine.submit(state.session_id, envelope, data, approval,
                      expected_revision=state.revision)
    assert engine.store.get(state.session_id) == resumed
