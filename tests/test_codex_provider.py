"""No real provider calls: test the batch with a deterministic transport."""
from pathlib import Path
import pytest

from automation.codex_provider import (
    AttemptLedger, ProviderStopped, codex_arguments, run_batch, _environment,
)
from automation.providers import ProviderResult, prepare_request
from test_orchestrator import controller, response
from test_workspace import fixture_repo


class FakeTransport:
    def __init__(self, engine, session, steps):
        self.engine = engine
        self.session = session
        self.steps = iter(steps)
        self.calls = 0

    def generate(self, request, **kwargs):
        self.calls += 1
        before, after, decision = next(self.steps)
        envelope, data = response(self.engine.store.get(self.session), before, after, decision)
        return ProviderResult(envelope, data)


def test_batch(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True, task_text="Improve source")
    approval = engine.approve(state.session_id, confirmed=True)
    transport = FakeTransport(engine, state.session_id,
                              [("original", "candidate", "CONTINUE"),
                               ("candidate", "bad", "CONTINUE"),
                               ("candidate", "final", "DONE")])
    reports = []
    state = run_batch(engine, state.session_id, transport, include=["src/a.txt"],
                      max_calls=3, approved=True, approval=approval,
                      on_iteration=lambda s, r: reports.append(r))
    assert state.state == "COMPLETED"
    assert transport.calls == 3
    assert reports[1].rollback_status == "pass"


def test_attempt_claim_persists(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    request = prepare_request(engine, state.session_id)
    AttemptLedger(engine.store).claim(request)
    with pytest.raises(ProviderStopped):
        AttemptLedger(engine.store).claim(request)


def test_no_approval_no_calls(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    transport = FakeTransport(engine, state.session_id, [])
    with pytest.raises(ValueError):
        run_batch(engine, state.session_id, transport, include=[], max_calls=1,
                  approved=False, approval=None)
    assert transport.calls == 0


def test_provider_failure_not_retried(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)
    transport = FakeTransport(engine, state.session_id, [])
    with pytest.raises(StopIteration):
        run_batch(engine, state.session_id, transport, include=[], max_calls=3,
                  approved=True, approval=approval)
    assert transport.calls == 1
    with pytest.raises(ProviderStopped):
        run_batch(engine, state.session_id, transport, include=[], max_calls=1,
                  approved=True, approval=approval)
    assert transport.calls == 1


def test_revision_change_rejects_response(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)

    class Stale:
        def generate(self, request, **kwargs):
            envelope, data = response(engine.store.get(state.session_id), "original", "candidate")
            engine.pause(state.session_id)
            engine.resume(state.session_id)
            return ProviderResult(envelope, data)

    with pytest.raises(ValueError):
        run_batch(engine, state.session_id, Stale(), include=[], max_calls=1,
                  approved=True, approval=approval)
    assert engine.store.get(state.session_id).iteration == 0


def test_launch_policy(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key")
    monkeypatch.setenv("CODEX_API_KEY", "not-a-real-key")
    env = _environment(tmp_path / "codex", tmp_path / "home", tmp_path)
    assert "OPENAI_API_KEY" not in env and "CODEX_API_KEY" not in env
    argv = codex_arguments(tmp_path / "schema.json", tmp_path / "response.json")
    assert 'forced_login_method="chatgpt"' in argv
    assert 'features.shell_tool=false' in argv
    assert "--ignore-user-config" in argv and "--ignore-rules" in argv
    assert "--ephemeral" in argv
    assert "--dangerously-bypass-approvals-and-sandbox" not in argv
    assert argv[-1] == "-"
