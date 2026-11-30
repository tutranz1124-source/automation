from pathlib import Path
import json
import pytest

from automation.manual_bridge import load_response, load_task, prepare_prompt
from automation.session_lock import session_lock, SessionBusy
from test_orchestrator import controller, response
from test_workspace import fixture_repo


def test_task_file(tmp_path):
    path = tmp_path / "task.txt"
    path.write_text("Implement feature", encoding="utf-8")
    assert load_task(path) == "Implement feature"
    path.write_bytes(b"\0")
    with pytest.raises(ValueError):
        load_task(path)


def test_local_lock(tmp_path):
    path = tmp_path / "session.guard"
    with session_lock(path):
        with pytest.raises(SessionBusy), session_lock(path):
            pass
    assert path.exists()
    with session_lock(path):
        pass


def test_prompt_pause_resume(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True, task_text="Change a file")
    text = prepare_prompt(engine, state.session_id, ["src/a.txt"])
    assert "Change a file" in text and "original" in text
    assert str(profile.project.root) not in text
    paused = engine.pause(state.session_id)
    assert paused.state == "PAUSED"
    with pytest.raises(ValueError):
        prepare_prompt(engine, state.session_id)
    resumed = engine.resume(state.session_id)
    assert resumed.state == "WAITING_FOR_PROVIDER"
    assert engine.store.get_task(state.session_id) == "Change a file"


def test_file_import_and_release(controller, tmp_path):
    root, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    envelope, data = response(state, "original", "candidate", "DONE")
    e = tmp_path / "response.json"
    p = tmp_path / "change.patch"
    e.write_text(envelope.model_dump_json(), encoding="utf-8")
    p.write_bytes(data)
    assert load_response(e, p, 10000) == (envelope, data)
    with pytest.raises(ValueError):
        load_response(e, None, 10000)
    with pytest.raises(ValueError):
        load_response(e, p, 1)
    approval = engine.approve(state.session_id, confirmed=True)
    state, _ = engine.submit(state.session_id, envelope, data, approval)
    assert state.state == "COMPLETED"
    with pytest.raises(ValueError):
        engine.release(state.session_id, confirmed=False)
    branch = engine.release(state.session_id, confirmed=True)
    assert branch == "automation/" + state.worktree_id
    assert not (engine.manager.worktrees / state.worktree_id).exists()
    assert (root / "src/a.txt").read_text() == "original\n"


def test_resume_ambiguous_intent(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    state = engine._move(state, "VALIDATING_PATCH", "test_interruption", iteration=1)
    resumed = engine.resume(state.session_id)
    assert resumed.state == "RECOVERY_REQUIRED"
    assert resumed.iteration == 1
    assert engine.inspect(state.session_id)["state"]["state"] == "RECOVERY_REQUIRED"


def test_duplicate_manual_envelope_rejected(tmp_path):
    path = tmp_path / "response.json"
    path.write_bytes(b'{"schema_version":1,"session_id":"s","task_id":"t",'
                     b'"iteration":1,"base_commit":"' + b'a'*40 +
                     b'","decision":"CONTINUE","decision":"DONE","summary":"done",'
                     b'"artifact_type":"none","artifact_reference":null,"expected_files":[]}')
    with pytest.raises(ValueError):
        load_response(path, None, 10000)


def test_manual_bundle_prompt(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True, task_text="Change a file")
    prompt = prepare_prompt(engine, state.session_id, ["src/a.txt"], bundle=True)
    context = json.loads(prompt.split("\n\n", 1)[1])
    assert "exactly two keys" in prompt
    assert set(context["response_template"]) == {"envelope", "patch"}
    assert context["response_template"]["envelope"]["session_id"] == state.session_id
    assert context["selected_source_files"]["src/a.txt"] == "original\n"


def test_prompt_snapshot_matches_embedded_binding(controller):
    from automation.manual_bridge import prepare_prompt_snapshot
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True, task_text="Change a file")
    snapshot, prompt = prepare_prompt_snapshot(engine, state.session_id, ["src/a.txt"])
    context = json.loads(prompt.split("\n\n", 1)[1])
    assert snapshot == state
    assert context["session_id"] == snapshot.session_id
    assert context["iteration"] == snapshot.iteration + 1
    assert context["base_commit"] == snapshot.last_accepted_commit
