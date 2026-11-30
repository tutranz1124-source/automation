from pathlib import Path
import sqlite3
import pytest
import yaml
from pydantic import ValidationError
from automation.cli import main
from automation.config import load_profile, profile_digest
from automation.contracts import PatchEnvelope, ProjectProfile, RunState
from automation.runtime import Runtime
from automation.store import StateConflict, StateStore

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "example.yaml"


@pytest.fixture
def profile():
    return load_profile(EXAMPLE)


@pytest.fixture
def session(tmp_path, profile):
    runtime = Runtime.initialize(tmp_path / "runtime")
    store = StateStore(runtime.database)
    store.initialize()
    state = RunState(
        schema_version=1, session_id="session1", task_id="task1", project_id="project1",
        state="INITIALIZED", iteration=0, consecutive_failures=0,
        original_commit="a"*40, last_accepted_commit="a"*40, candidate_commit=None,
        worktree_id="worktree1", profile_digest=profile_digest(profile),
        pending_operation_id=None, revision=0, updated_at="initial", stop_reason=None,
    )
    return store, store.create(state, profile)


def test_example(profile):
    assert profile.verification.mode == "blocked"
    assert len(profile_digest(profile)) == 64


@pytest.mark.parametrize("change", [
    {"schema_version": 2}, {"unexpected": True},
    {"execution": {}}, {"workspace": {"strategy": "git_worktree",
       "require_clean_origin": True, "auto_push": True, "auto_merge": False}},
])
def test_invalid_profile(profile, change):
    with pytest.raises(ValidationError):
        ProjectProfile.model_validate({**profile.model_dump(), **change})


@pytest.mark.parametrize("content", ["x: 1\nx: 2\n", "x: &a 1\ny: *a\n"])
def test_ambiguous_yaml(tmp_path, content):
    path = tmp_path / "bad.yaml"
    path.write_text(content)
    with pytest.raises(yaml.YAMLError):
        load_profile(path)


def test_profile_size(tmp_path):
    path = tmp_path / "large.yaml"
    path.write_bytes(b"x" * (128 * 1024 + 1))
    with pytest.raises(ValueError):
        load_profile(path)


def test_trusted_network_conflict(profile):
    raw = profile.model_dump()
    raw["verification"]["mode"] = "trusted_project"
    with pytest.raises(ValidationError):
        ProjectProfile.model_validate(raw)


@pytest.mark.parametrize("change", [
    {"decision": "CONTINUE"}, {"artifact_reference": "foo.patch"},
    {"expected_files": ["src/a.py"]}, {"base_commit": "abc"},
])
def test_no_artifact_contract(change):
    raw = dict(schema_version=1, session_id="s", task_id="t", iteration=1,
               base_commit="a"*40, decision="DONE", summary="Done", artifact_type="none",
               artifact_reference=None, expected_files=[])
    assert PatchEnvelope.model_validate(raw).decision == "DONE"
    with pytest.raises(ValidationError):
        PatchEnvelope.model_validate({**raw, **change})


def test_store_revision_and_reopen(session, profile):
    store, state = session
    update = state.model_copy(update={"state": "COLLECTING_CONTEXT", "pending_operation_id": "op1"})
    saved = store.save(update, expected_revision=0, outcome="intent")
    assert saved.revision == 1
    reopened = StateStore(store.path)
    reopened.initialize()
    assert reopened.get(state.session_id) == saved
    assert profile_digest(reopened.get_profile(state.session_id)) == profile_digest(profile)
    assert [event["revision"] for event in reopened.history(state.session_id)] == [0, 1]
    assert reopened.history(state.session_id)[1]["operation_id"] == "op1"
    with pytest.raises(StateConflict):
        store.save(update, expected_revision=0, outcome="stale")


def test_immutable_identity(session):
    store, state = session
    with pytest.raises(ValueError):
        store.save(state.model_copy(update={"profile_digest": "b"*64}),
                   expected_revision=0, outcome="invalid")
    assert store.get(state.session_id).revision == 0
    assert len(store.history(state.session_id)) == 1


def test_event_failure_rolls_back(session):
    store, state = session
    with store.connection(write=True) as db:
        db.execute("""CREATE TRIGGER fail_event BEFORE INSERT ON events
            BEGIN SELECT RAISE(ABORT, 'event failure'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        store.save(state.model_copy(update={"state": "COLLECTING_CONTEXT"}),
                   expected_revision=0, outcome="intent")
    assert store.get(state.session_id).revision == 0


def test_future_schema(tmp_path):
    path = tmp_path / "future.db"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(RuntimeError):
        StateStore(path).initialize()


def test_cli(tmp_path, capsys):
    assert main(["--runtime", str(tmp_path / "rt"), "init"]) == 0
    assert (tmp_path / "rt" / "state.sqlite3").exists()
    assert main(["validate-profile", str(EXAMPLE)]) == 0
    assert '"execution_available": false' in capsys.readouterr().out


def test_stored_profile_digest_mismatch(session, profile):
    store, state = session
    raw = profile.model_dump()
    raw["project"]["name"] = "Changed behind state"
    changed = ProjectProfile.model_validate(raw)
    with store.connection(write=True) as db:
        db.execute("UPDATE sessions SET profile_json=? WHERE session_id=?",
                   (changed.model_dump_json(), state.session_id))
    with pytest.raises(StateConflict):
        store.get_profile(state.session_id)


def test_db_sidecar_redirect(tmp_path):
    db = tmp_path / "state.sqlite3"
    outside = tmp_path / "outside"
    outside.write_bytes(b"preserve")
    sidecar = tmp_path / "state.sqlite3-journal"
    try:
        sidecar.symlink_to(outside)
    except OSError:
        pytest.skip("Symlinks unavailable")
    with pytest.raises(ValueError):
        StateStore(db).initialize()
    assert outside.read_bytes() == b"preserve"
    assert not db.exists()


def test_list_rejects_mismatched_stored_revision(session):
    store, state = session
    with store.connection(write=True) as db:
        db.execute("UPDATE sessions SET revision=revision+1 WHERE session_id=?", (state.session_id,))
    with pytest.raises(StateConflict):
        store.list_sessions()


def test_cli_safe_error_category(tmp_path, caplog):
    import logging
    with caplog.at_level(logging.ERROR, logger="automation"):
        assert main(["validate-profile", str(tmp_path / "PRIVATE-missing.yaml")]) == 1
    assert "[LOCAL_IO_ERROR]" in caplog.text
    assert "PRIVATE-missing.yaml" not in caplog.text


def test_recent_projects_reuse_latest_settings_without_mutating_history(session, profile):
    store, state = session
    raw = profile.model_dump()
    raw["project"]["name"] = "Latest name"
    raw["verification"]["mode"] = "trusted_project"
    raw["security"]["require_network_denial"] = False
    latest = ProjectProfile.model_validate(raw)
    new = state.model_copy(update={"session_id": "session2", "task_id": "task2",
                                   "worktree_id": "worktree2",
                                   "profile_digest": profile_digest(latest)})
    store.create(new, latest, task_text="PRIVATE task")
    rows = store.recent_project_profiles()
    assert rows == [{"session_id": "session2", "name": "Latest name",
                     "root": latest.project.root, "digest": profile_digest(latest)}]
    reused = store.reusable_profile(new.session_id)
    assert reused["source_digest"] == profile_digest(latest)
    safe = ProjectProfile.model_validate(reused["profile"])
    assert safe.verification.mode == "blocked"
    assert safe.security.require_network_denial
    assert safe.verification.commands == latest.verification.commands
    assert safe.project == latest.project
    assert store.get_profile(new.session_id) == latest
    assert store.get_task(new.session_id) == "PRIVATE task"


def test_recent_projects_reject_corrupt_binding(session):
    store, state = session
    with store.connection(write=True) as db:
        db.execute("UPDATE sessions SET revision=revision+1 WHERE session_id=?", (state.session_id,))
    with pytest.raises(StateConflict):
        store.recent_project_profiles()
