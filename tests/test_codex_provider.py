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
    assert state.state == "COMPLETED", [r.model_dump() for r in reports]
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


def test_uncertain_provider_blocks_submit_release_and_next_call(controller):
    from automation.codex_provider import ProviderUncertain
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)

    class Uncertain:
        def generate(self, request, **kwargs):
            raise ProviderUncertain("injected unknown cleanup")

    with pytest.raises(ProviderUncertain):
        run_batch(engine, state.session_id, Uncertain(), include=[], max_calls=1,
                  approved=True, approval=approval)
    ledger = AttemptLedger(engine.store)
    assert ledger.history(state.session_id)[0]["status"] == "uncertain"
    envelope, patch = response(state, "original", "candidate")
    with pytest.raises(ProviderStopped):
        engine.submit(state.session_id, envelope, patch, approval)
    with pytest.raises(ValueError):
        ledger.acknowledge(state.session_id, 1, confirmed=False)
    with pytest.raises(ProviderStopped):
        run_batch(engine, state.session_id, Uncertain(), include=[], max_calls=1,
                  approved=True, approval=approval)
    ledger.acknowledge(state.session_id, 1, confirmed=True)
    assert ledger.history(state.session_id)[0]["status"] == "stopped"
    with pytest.raises(ProviderStopped):
        run_batch(engine, state.session_id, Uncertain(), include=[], max_calls=1,
                  approved=True, approval=approval)
    state, _ = engine.submit(state.session_id, envelope, patch, approval)
    assert state.iteration == 1


def test_started_attempt_blocks_release(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    ledger = AttemptLedger(engine.store)
    ledger.claim(prepare_request(engine, state.session_id))
    engine.cancel_waiting(state.session_id)
    with pytest.raises(ProviderStopped):
        engine.release(state.session_id, confirmed=True)
    ledger.acknowledge(state.session_id, 1, confirmed=True)
    assert engine.release(state.session_id, confirmed=True).startswith("automation/")


def test_live_transport_requires_permission_attestation(controller, tmp_path):
    from automation.codex_provider import CodexTransport
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    transport = CodexTransport(tmp_path / "fake", "a"*64, tmp_path / "home", tmp_path / "scratch")
    with pytest.raises(ProviderStopped, match="permission tests"):
        run_batch(engine, state.session_id, transport, include=[], max_calls=1,
                  approved=True, approval=None)
    assert AttemptLedger(engine.store).history(state.session_id) == []


def test_preflight_rejects_api_key_login(tmp_path, monkeypatch):
    from automation import codex_provider as module
    from automation.verification import ProcessResult
    home = tmp_path / "home"
    home.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    transport = module.CodexTransport(tmp_path / "codex", "a"*64, home, scratch)
    outputs = iter([b"codex-cli 0.150.0", b"--ephemeral --ignore-user-config --ignore-rules --skip-git-repo-check --output-schema --output-last-message",
                    b"Logged in using an API key"])
    monkeypatch.setattr(module, "_checked_run", lambda *args, **kwargs:
                        ProcessResult("pass", 0, 1, next(outputs), False, True))
    with pytest.raises(ProviderStopped, match="ChatGPT login"):
        transport.preflight(timeout=30)
    assert list(scratch.iterdir()) == []


def test_uncertain_preflight_preserves_scratch(tmp_path, monkeypatch):
    from automation import codex_provider as module
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    transport = module.CodexTransport(tmp_path / "codex", "a"*64, tmp_path, scratch)

    def uncertain(*args, **kwargs):
        raise module.ProviderUncertain("unknown")

    monkeypatch.setattr(module, "_checked_run", uncertain)
    with pytest.raises(module.ProviderUncertain):
        transport.preflight(timeout=30)
    assert len(list(scratch.iterdir())) == 1


def test_provider_check_reports_only_safe_metadata(tmp_path):
    from automation.codex_provider import check_provider
    from automation.store import StateStore
    store = StateStore(tmp_path / "state.sqlite3")
    store.initialize()

    class LocalProbe:
        def preflight(self, *, timeout):
            assert timeout == 45
            return {"version": "0.150.0", "required_flags_present": True,
                    "chatgpt_login_reported": True, "executable_sha256": "a"*64,
                    "policy_sha256": "b"*64}

    result = check_provider(store, tmp_path, LocalProbe())
    assert result["preflight_passed"]
    assert result["inference_requested"] is False
    assert result["sandbox_verified"] is False
    assert check_provider(store, tmp_path, LocalProbe()) == result


def test_uncertain_probe_requires_acknowledgement(tmp_path):
    from automation.codex_provider import check_provider, acknowledge_provider_probe, ProviderUncertain
    from automation.store import StateStore
    from types import SimpleNamespace
    store = StateStore(tmp_path / "state.sqlite3")
    store.initialize()

    class Broken:
        def preflight(self, *, timeout):
            raise ProviderUncertain("unknown cleanup")

    with pytest.raises(ProviderUncertain):
        check_provider(store, tmp_path, Broken())
    with pytest.raises(ProviderStopped, match="Unresolved compatibility probe"):
        check_provider(store, tmp_path, Broken())
    with pytest.raises(ProviderStopped, match="Unresolved compatibility probe"):
        AttemptLedger(store).claim(SimpleNamespace())
    with pytest.raises(ValueError):
        acknowledge_provider_probe(store, tmp_path, confirmed=False)
    acknowledge_provider_probe(store, tmp_path, confirmed=True)
    with pytest.raises(ProviderUncertain):
        check_provider(store, tmp_path, Broken())


def test_known_probe_failure_can_be_rechecked(tmp_path):
    from automation.codex_provider import check_provider
    from automation.store import StateStore
    store = StateStore(tmp_path / "state.sqlite3")
    store.initialize()

    class Broken:
        def preflight(self, *, timeout):
            raise ProviderStopped("missing flags")

    for _ in range(2):
        with pytest.raises(ProviderStopped, match="missing flags"):
            check_provider(store, tmp_path, Broken())


def test_provider_path_excludes_relative_entries(tmp_path):
    import os
    env = _environment(tmp_path / "codex", tmp_path / "home", tmp_path / "scratch")
    assert all(Path(entry).is_absolute() for entry in env["PATH"].split(os.pathsep))


def test_preflight_returns_sanitized_version(tmp_path, monkeypatch):
    from automation import codex_provider as module
    from automation.verification import ProcessResult
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    transport = module.CodexTransport(tmp_path / "codex", "a"*64, tmp_path, scratch)
    outputs = iter([b"codex-cli 0.150.0\n", b"--ephemeral --ignore-user-config --ignore-rules --skip-git-repo-check --output-schema --output-last-message",
                    b"Logged in using ChatGPT\n"])
    monkeypatch.setattr(module, "_checked_run", lambda *args, **kwargs:
                        ProcessResult("pass", 0, 1, next(outputs), False, True))
    result = transport.preflight(timeout=30)
    assert result["version"] == "0.150.0"
    assert result["chatgpt_login_reported"] is True
    assert len(result["policy_sha256"]) == 64
    assert list(scratch.iterdir()) == []


def test_preflight_session_change_prevents_inference(controller, tmp_path, monkeypatch):
    from automation import codex_provider as module
    import sys
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)
    home = tmp_path / "dedicated-home"
    home.mkdir()
    transport = module.CodexTransport.create(Path(sys.executable).resolve(), home,
                                             engine.verifier.scratch_root)
    calls = []

    def preflight(self, **kwargs):
        engine.pause(state.session_id)

    def generate(self, *args, **kwargs):
        calls.append("inference")
        pytest.fail("Stale prompt disclosed")

    monkeypatch.setattr(module.CodexTransport, "preflight", preflight)
    monkeypatch.setattr(module.CodexTransport, "generate", generate)
    with pytest.raises(ProviderStopped, match="Session changed before inference"):
        run_batch(engine, state.session_id, transport, include=["src/a.txt"],
                  max_calls=1, approved=True, approval=approval, compatibility_confirmed=True)
    assert not calls
    assert engine.store.get(state.session_id).state == "PAUSED"
    assert AttemptLedger(engine.store).history(state.session_id)[0]["status"] == "stopped"


def test_provider_home_inside_runtime_refused(controller, monkeypatch):
    from automation import codex_provider as module
    import sys
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    approval = engine.approve(state.session_id, confirmed=True)
    home = engine.store.path.parent / "provider-home"
    home.mkdir()
    transport = module.CodexTransport.create(Path(sys.executable).resolve(), home,
                                             engine.verifier.scratch_root)
    monkeypatch.setattr(module.CodexTransport, "preflight",
                        lambda *a, **k: pytest.fail("Unexpected provider launch"))
    with pytest.raises(ValueError):
        run_batch(engine, state.session_id, transport, include=[], max_calls=1,
                  approved=True, approval=approval, compatibility_confirmed=True)
    assert AttemptLedger(engine.store).history(state.session_id) == []
