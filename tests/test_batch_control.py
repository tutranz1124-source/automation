"""Provider-control tests use fake callbacks and disposable fixtures only."""
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from automation import batch_control
from automation.batch_control import BatchController
from automation.codex_provider import ProviderStopped, run_batch, AttemptLedger
from automation.providers import prepare_request
from automation.session_lock import SessionBusy
from test_orchestrator import controller
from test_workspace import fixture_repo


def test_batch_controller_stop_identity(monkeypatch):
    session = "a" * 32
    state = SimpleNamespace(state="WAITING_FOR_PROVIDER", revision=7,
                            profile_digest="b"*64, model_dump=lambda **kwargs: {"state": "WAITING_FOR_PROVIDER"})
    engine = SimpleNamespace(store=SimpleNamespace(get=lambda s: state),
                             approve=lambda s, confirmed: object())
    control = BatchController(engine, object())
    entered, exited = Event(), Event()
    errors = []
    results = []

    def fake_batch(*args, **kwargs):
        entered.set()
        assert kwargs["expected_revision"] == 7
        assert kwargs["reviewed_prompt_digest"] == "c"*64
        assert kwargs["diagnostic_note"] == "reviewed"
        assert kwargs["compatibility_confirmed"] is True
        assert exited.wait(5)
        assert kwargs["cancelled"]()
        return state

    monkeypatch.setattr(batch_control, "run_batch", fake_batch)
    options = dict(include=[], diagnostic_note="reviewed", max_calls=3,
                   expected_revision=7, approved_profile_digest="b"*64,
                   reviewed_prompt_digest="c"*64, approve_provider=True, approve_trusted=True)

    def worker():
        try:
            results.append(control.run(session, **options))
        except BaseException as exc:
            errors.append(exc)

    thread = Thread(target=worker)
    thread.start()
    try:
        assert entered.wait(5)
        job = control.status()["active"]
        assert job["session_id"] == session
        with pytest.raises(SessionBusy):
            control.run(session, **options)
        with pytest.raises(SessionBusy):
            control.stop(session, "d"*32)
        with pytest.raises(SessionBusy):
            control.stop("e"*32, job["job_id"])
        assert control.stop(session, job["job_id"])["stop_requested"]
        assert control.status()["active"]["stop_requested"]
    finally:
        exited.set()
        thread.join(6)
    assert not thread.is_alive()
    assert not errors
    assert results[0]["stop_requested"]
    assert control.status()["active"] is None


def test_preview_digest_and_note_binding(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)
    preview = prepare_request(engine, state.session_id, ["src/a.txt"], "reviewed detail")
    assert "reviewed detail" in preview.prompt

    class NeverCalled:
        def generate(self, *args, **kwargs):
            pytest.fail("Stale review must not call a provider")

    with pytest.raises(ProviderStopped, match="Reviewed prompt changed"):
        run_batch(engine, state.session_id, NeverCalled(), include=["src/a.txt"],
                  max_calls=1, approved=True, approval=approval,
                  expected_revision=state.revision, reviewed_prompt_digest=preview.prompt_digest,
                  diagnostic_note="different detail")
    assert AttemptLedger(engine.store).history(state.session_id) == []


def test_batch_stale_revision_before_launch(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)
    engine.pause(state.session_id)
    engine.resume(state.session_id)
    with pytest.raises(ProviderStopped, match="Session changed"):
        run_batch(engine, state.session_id, object(), include=[], max_calls=1,
                  approved=True, approval=approval, expected_revision=state.revision)
    assert AttemptLedger(engine.store).history(state.session_id) == []


def test_missing_approval_does_not_register_job():
    control = BatchController(SimpleNamespace(), object())
    with pytest.raises(ValueError):
        control.run("a"*32, include=[], diagnostic_note="", max_calls=1,
                    expected_revision=0, approved_profile_digest="b"*64,
                    reviewed_prompt_digest="c"*64, approve_provider=False, approve_trusted=True)
    assert control.status()["active"] is None
