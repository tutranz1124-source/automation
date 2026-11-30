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


def test_context_suggestions_match_checkpoint(controller):
    from automation.context_suggestions import suggest_context
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True, task_text="Fix src/a.txt")
    result = suggest_context(engine, state.session_id)
    assert result["revision"] == state.revision
    assert result["base_commit"] == state.last_accepted_commit
    assert result["profile_digest"] == state.profile_digest
    assert [f["path"] for f in result["files"]] == ["src/a.txt"]
    assert "original" not in json.dumps(result)
    assert engine.store.get(state.session_id) == state
    engine.pause(state.session_id)
    with pytest.raises(ValueError):
        suggest_context(engine, state.session_id)


def test_context_ranking_scope_budget_and_order():
    from automation.context_suggestions import rank_tree
    def entry(path, size, mode="100644"):
        return f"{mode} blob {'a'*40} {size}\t{path}\0".encode()
    raw = b"".join([
        entry("src/importParser.py", 40000),
        entry("src/import_validation.py", 30000),
        entry("src/helper.py", 100),
        entry("src/.env", 10),
        entry("src/import_secret.py", 10),
        entry("outside/import.py", 1),
        entry("src/import_link.py", 1, mode="120000"),
        entry("src/import_large.py", 70000),
    ])
    rows, total = rank_tree(raw, "import parser", ["src/helper.py"], ["src/"], ["*secret*"])
    assert [r["path"] for r in rows] == ["src/importParser.py", "src/helper.py"]
    assert total == 40100
    assert rows[1]["reasons"] == ["Changed in previous iteration"]
    assert rank_tree(raw, "unrelated task", [], ["src/"], ["*secret*"]) == ([], 0)
    with pytest.raises(ValueError):
        rank_tree(raw[:-1], "import", [], ["src/"], [])


def test_local_diagnostic_classification_and_reviewed_note(controller):
    from automation.local_diagnostics import classify_log, local_diagnostics
    from automation.manual_bridge import prepare_prompt_snapshot
    assert classify_log(b"AssertionError: PRIVATE", "fail") == ["assertion"]
    assert classify_log(b"ModuleNotFoundError: PRIVATE", "fail") == ["missing_dependency"]
    assert classify_log(b"anything", "timeout") == ["timeout"]
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    envelope, data = response(state, "original", "bad", "CONTINUE")
    state, report = engine.submit(state.session_id, envelope, data,
                                  engine.approve(state.session_id, confirmed=True))
    assert report.verification_status == "fail"
    result = local_diagnostics(engine, state.session_id, 1)
    assert result["iteration"] == 1
    assert result["checks"]
    _, plain = prepare_prompt_snapshot(engine, state.session_id)
    assert "operator_reviewed_diagnostic" not in plain
    _, noted = prepare_prompt_snapshot(engine, state.session_id, diagnostic_note="Reviewed failure")
    assert json.loads(noted.split("\n\n", 1)[1])["operator_reviewed_diagnostic"] == "Reviewed failure"
    with pytest.raises(ValueError):
        prepare_prompt_snapshot(engine, state.session_id, diagnostic_note="x"*2001)


def test_handoff_exports_accepted_net_changes_after_release(controller):
    from automation.handoff import export_handoff
    from test_workspace import git
    root, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    with pytest.raises(ValueError):
        export_handoff(engine, state.session_id)
    envelope, data = response(state, "original", "candidate", "CONTINUE")
    state, _ = engine.submit(state.session_id, envelope, data, engine.approve(state.session_id, confirmed=True))
    envelope, data = response(state, "candidate", "bad", "CONTINUE")
    state, report = engine.submit(state.session_id, envelope, data, engine.approve(state.session_id, confirmed=True))
    assert report.rollback_status == "pass"
    state = engine.cancel_waiting(state.session_id)
    exported = export_handoff(engine, state.session_id)
    assert exported["state"] == "CANCELLED"
    assert exported["files"] == [{"path":"src/a.txt","kind":"M"}]
    assert "+candidate" in exported["patch"]
    assert "+bad" not in exported["patch"]
    assert exported["base_commit"] == state.original_commit
    assert exported["accepted_commit"] == state.last_accepted_commit
    assert git(root, "status", "--porcelain") == b""
    assert (root / "src/a.txt").read_text() == "original\n"
    engine.release(state.session_id, confirmed=True)
    assert export_handoff(engine, state.session_id) == exported
    git(root, "update-ref", "refs/heads/" + exported["branch"], state.original_commit)
    from automation.patch_engine import RecoveryRequired
    with pytest.raises(RecoveryRequired):
        export_handoff(engine, state.session_id)


def test_compact_prompt_preserves_task_source_and_response_binding(controller):
    from automation.manual_bridge import prepare_prompt_snapshot
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True, task_text="Sửa lỗi nhập dữ liệu")
    envelope, data = response(state, "original", "bad", "CONTINUE")
    state, report = engine.submit(state.session_id, envelope, data,
                                  engine.approve(state.session_id, confirmed=True))
    assert report.verification_status == "fail"
    for bundle in (False, True):
        a, normal = prepare_prompt_snapshot(engine, state.session_id, ["src/a.txt"],
                                            bundle=bundle, diagnostic_note="Đã kiểm tra")
        b, compact = prepare_prompt_snapshot(engine, state.session_id, ["src/a.txt"],
                                             bundle=bundle, diagnostic_note="Đã kiểm tra", compact=True)
        assert a == b == state
        full = json.loads(normal.split("\n\n", 1)[1])
        small = json.loads(compact.split("\n\n", 1)[1])
        for key in ("schema_version", "session_id", "task_id", "detail_policy"):
            full["previous_feedback"].pop(key)
        assert small == full
        assert len(compact.encode("utf-8")) < len(normal.encode("utf-8"))


def test_ide_location_verified_and_released(controller):
    from automation.ide import workspace_location
    root, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    result = workspace_location(engine, state.session_id)
    assert result["revision"] == state.revision
    assert result["origin_path"] == str(root.resolve())
    assert result["worktree_path"] == str(engine.manager.worktrees / state.worktree_id)
    assert result["accepted_commit"] == state.last_accepted_commit
    assert result["released"] is False
    assert engine.store.get(state.session_id) == state
    worktree = Path(result["worktree_path"])
    (worktree / "src/a.txt").write_text("unexpected\n")
    from automation.patch_engine import RecoveryRequired
    with pytest.raises(RecoveryRequired):
        workspace_location(engine, state.session_id)
    (worktree / "src/a.txt").write_bytes(b"original\n")
    state = engine.cancel_waiting(state.session_id)
    engine.release(state.session_id, confirmed=True)
    result = workspace_location(engine, state.session_id)
    assert result["released"] is True
    assert result["worktree_path"] is None
    assert result["origin_path"] == str(root.resolve())


def test_released_checkpoint_review_rejects_reappearing_folder(controller):
    from automation.ide import workspace_location
    from automation.handoff import export_handoff
    from automation.patch_engine import RecoveryRequired
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    state = engine.cancel_waiting(state.session_id)
    engine.release(state.session_id, confirmed=True)
    assert workspace_location(engine, state.session_id)["released"]
    assert export_handoff(engine, state.session_id)["bytes"] == 0
    path = engine.manager.worktrees / state.worktree_id
    path.mkdir()
    (path / "keep.txt").write_bytes(b"unexpected")
    for inspect in (workspace_location, export_handoff):
        with pytest.raises(RecoveryRequired):
            inspect(engine, state.session_id)
    assert (path / "keep.txt").read_bytes() == b"unexpected"


@pytest.mark.parametrize("path", [
    "src/id_ed25519", "src/auth.json", "src/.kube/config",
    "src/service-account-prod.json", "src/data.sqlite3", "src/terraform.tfstate",
    "src/credentials.yaml", "src/.codex/settings.json",
])
def test_disclosure_rejects_sensitive_paths(path):
    from automation.disclosure import check_disclosure_path
    with pytest.raises(ValueError, match="Sensitive context path"):
        check_disclosure_path(path)


@pytest.mark.parametrize("value", [
    "-----BEGIN PRIVATE KEY-----",
    "ghp_" + "x" * 36,
    "AKIA" + "X" * 16,
    "sk-proj-" + "x" * 32,
    "postgresql://fixture:private-value@localhost/db",
    'Authorization: Bearer ' + "x" * 30,
])
def test_disclosure_signatures_do_not_echo_values(value):
    from automation.disclosure import check_disclosure_text
    with pytest.raises(ValueError, match="Possible credential") as exc:
        check_disclosure_text(value, field="selected source")
    assert value not in str(exc.value)


def test_sensitive_task_blocks_both_prompt_formats(controller):
    from automation.providers import prepare_request
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True, task_text="Fix with ghp_" + "x" * 36)
    for prepare in (prepare_prompt, prepare_request):
        with pytest.raises(ValueError, match="Possible credential in task"):
            prepare(engine, state.session_id)
    assert engine.store.get(state.session_id) == state


def test_sensitive_selected_source_blocks_both_prompt_formats(controller):
    from automation.providers import prepare_request
    root, engine, profile = controller
    (root / "src" / "private.txt").write_text("fixture = 'ghp_" + "x" * 36 + "'\n")
    git = engine.manager.git
    git.run(root, "add", "src/private.txt")
    git.run(root, "commit", "-m", "Add synthetic disclosure fixture")
    state = engine.start(profile, confirmed=True, task_text="Fix source")
    for prepare in (prepare_prompt, prepare_request):
        with pytest.raises(ValueError, match="Possible credential in selected source"):
            prepare(engine, state.session_id, ["src/private.txt"])
        assert prepare(engine, state.session_id, ["src/a.txt"])
    assert engine.store.get(state.session_id) == state


def test_sensitive_diagnostic_note_blocks_both_prompt_formats(controller):
    from automation.manual_bridge import prepare_prompt_snapshot
    from automation.providers import prepare_request
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True, task_text="Fix source")
    for prepare in (prepare_prompt_snapshot, prepare_request):
        with pytest.raises(ValueError, match="Possible credential in diagnostic note"):
            prepare(engine, state.session_id, diagnostic_note="ghp_" + "x" * 36)
        assert prepare(engine, state.session_id, diagnostic_note="Reviewed assertion failure")
    assert engine.store.get(state.session_id) == state


def test_disclosure_guard_preserves_normal_source():
    from automation.disclosure import check_disclosure_path, check_disclosure_text
    check_disclosure_path("src/authentication.py")
    check_disclosure_text('token = os.environ["API_TOKEN"]\nurl = "https://example.invalid"\n',
                          field="selected source")
