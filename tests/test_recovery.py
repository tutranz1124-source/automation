"""Crash injection around durable cross-store operation boundaries."""
import pytest

from automation.patch_engine import RecoveryRequired
from automation.store import StateConflict
from test_orchestrator import controller, response
from test_workspace import fixture_repo, git


def interrupted_submission(controller, monkeypatch, *, bad=False):
    root, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)
    envelope, data = response(state, "original", "bad" if bad else "candidate", "DONE")
    original = engine.artifacts.transition

    def interrupt(session, iteration, expected, new, operation, tree=None):
        if new == ("rolled_back" if bad else "accepted"):
            raise OSError("injected crash before final receipt")
        return original(session, iteration, expected, new, operation, tree)

    with monkeypatch.context() as patch:
        patch.setattr(engine.artifacts, "transition", interrupt)
        with pytest.raises(RecoveryRequired):
            engine.submit(state.session_id, envelope, data, approval)
    interrupted = engine.store.get(state.session_id)
    assert interrupted.state == "RECOVERY_REQUIRED"
    return root, engine, interrupted


def test_reconcile_accepted_ref_without_reapplying(controller, monkeypatch):
    root, engine, state = interrupted_submission(controller, monkeypatch)
    receipt = engine.artifacts.get(state.session_id, 1)
    assert receipt.status == "accepting"
    workspace = engine.manager.worktrees / state.worktree_id
    head = git(workspace, "rev-parse", "HEAD").decode().strip()
    with pytest.raises(ValueError):
        engine.reconcile(state.session_id, confirmed=False)
    with pytest.raises(StateConflict, match="revision changed"):
        engine.reconcile(state.session_id, confirmed=True, expected_revision=state.revision - 1)
    assert engine.store.get(state.session_id) == state
    assert engine.artifacts.get(state.session_id, 1).status == "accepting"
    result = engine.reconcile(state.session_id, confirmed=True, expected_revision=state.revision)
    assert result.state == "COMPLETED"
    assert result.last_accepted_commit == head
    assert engine.artifacts.get(state.session_id, 1).status == "accepted"
    assert engine.store.get_report(state.session_id, 1).verification_status == "pass"
    assert git(workspace, "rev-parse", "HEAD").decode().strip() == head
    assert (root / "src/a.txt").read_text() == "original\n"


def test_missing_exact_checkpoint_plan_blocks_recovery(controller, monkeypatch):
    _, engine, state = interrupted_submission(controller, monkeypatch)
    with engine.store.connection(write=True) as db:
        db.execute("DELETE FROM checkpoint_plans WHERE session_id=?", (state.session_id,))
    with pytest.raises(StateConflict):
        engine.reconcile(state.session_id, confirmed=True)
    assert engine.store.get(state.session_id) == state
    assert engine.artifacts.get(state.session_id, 1).status == "accepting"


def test_reconcile_rollback_without_replaying(controller, monkeypatch):
    root, engine, state = interrupted_submission(controller, monkeypatch, bad=True)
    workspace = engine.manager.worktrees / state.worktree_id
    assert (workspace / "src/a.txt").read_text() == "original\n"
    assert engine.artifacts.get(state.session_id, 1).status == "rolling_back"
    result = engine.reconcile(state.session_id, confirmed=True)
    assert result.state == "WAITING_FOR_PROVIDER"
    assert result.consecutive_failures == 1
    assert result.last_accepted_commit == state.original_commit
    report = engine.store.get_report(state.session_id, 1)
    assert report.rollback_status == "pass"
    assert report.verification_status == "fail"


def test_recovery_refuses_dirty_workspace(controller, monkeypatch):
    _, engine, state = interrupted_submission(controller, monkeypatch)
    target = engine.manager.worktrees / state.worktree_id / "src/a.txt"
    target.write_text("manual edit")
    with pytest.raises(RecoveryRequired):
        engine.reconcile(state.session_id, confirmed=True)
    assert target.read_text() == "manual edit"
    assert engine.store.get(state.session_id) == state


def test_reconcile_persisted_report(controller, monkeypatch):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)

    def interrupt(*args):
        raise OSError("after atomic report")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "_finish_report", interrupt)
        with pytest.raises(OSError):
            engine.submit(state.session_id, *response(state, "original", "candidate", "DONE"),
                          approval)
    assert engine.store.get(state.session_id).state == "RECOVERY_REQUIRED"
    report = engine.store.get_report(state.session_id, 1)
    assert engine.reconcile(state.session_id, confirmed=True).state == "COMPLETED"
    assert engine.store.get_report(state.session_id, 1) == report


def test_release_receipt_recovery(controller, monkeypatch):
    root, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    state = engine.cancel_waiting(state.session_id)
    workspace = engine.manager.worktrees / state.worktree_id

    def interrupt(*args):
        raise OSError("after worktree removal")

    with monkeypatch.context() as patch:
        patch.setattr(engine.store, "finish_release", interrupt)
        with pytest.raises(OSError):
            engine.release(state.session_id, confirmed=True)
    assert not workspace.exists()
    assert engine.store.get_release(state.session_id)["status"] == "started"
    branch = engine.release(state.session_id, confirmed=True)
    assert engine.store.get_release(state.session_id)["status"] == "completed"
    assert engine.release(state.session_id, confirmed=True) == branch
    assert git(root, "rev-parse", branch).decode().strip() == state.last_accepted_commit


def test_release_does_not_replay_unfinished_removal(controller, monkeypatch):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    state = engine.cancel_waiting(state.session_id)
    workspace = engine.manager.worktrees / state.worktree_id

    def interrupt(*args):
        raise OSError("before removal")

    with monkeypatch.context() as patch:
        patch.setattr(engine.manager, "release_clean", interrupt)
        with pytest.raises(OSError):
            engine.release(state.session_id, confirmed=True)
    with pytest.raises(RecoveryRequired):
        engine.release(state.session_id, confirmed=True)
    assert workspace.exists()
    assert engine.store.get_release(state.session_id)["status"] == "started"
