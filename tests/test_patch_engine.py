from pathlib import Path
import pytest

from automation.artifacts import ArtifactConflict, ArtifactStore
from automation.config import load_profile, profile_digest
from automation.contracts import PatchEnvelope, ProjectProfile, RunState
from automation.git import GitError
from automation.patch_engine import PatchEngine, RecoveryRequired
from automation.patches import parse_patch, validate_scope
from test_workspace import fixture_repo, git


PATCH = b"""diff --git a/src/a.txt b/src/a.txt
--- a/src/a.txt
+++ b/src/a.txt
@@ -1 +1 @@
-original
+candidate
"""
ADD = b"""diff --git a/src/new.txt b/src/new.txt
new file mode 100644
--- /dev/null
+++ b/src/new.txt
@@ -0,0 +1 @@
+new file
"""
DELETE = b"""diff --git a/src/a.txt b/src/a.txt
deleted file mode 100644
--- a/src/a.txt
+++ /dev/null
@@ -1 +0,0 @@
-original
"""


@pytest.fixture
def context(tmp_path, fixture_repo):
    root, manager = fixture_repo
    managed = manager.create(root)
    config = Path(__file__).resolve().parents[1] / "config" / "example.yaml"
    raw = load_profile(config).model_dump()
    raw["project"]["root"] = str(root)
    profile = ProjectProfile.model_validate(raw)
    state = RunState(
        schema_version=1, session_id="s1", task_id="t1", project_id="p1",
        state="APPLYING", iteration=1, consecutive_failures=0,
        original_commit=managed.original_commit, last_accepted_commit=managed.original_commit,
        candidate_commit=None, worktree_id=managed.lock_token, profile_digest=profile_digest(profile),
        pending_operation_id="apply1", revision=1, updated_at="2026-01-01T00:00:00Z", stop_reason=None,
    )
    artifacts = ArtifactStore(tmp_path / "patches.sqlite3")
    artifacts.initialize()
    return root, managed, profile, state, artifacts, PatchEngine(manager, artifacts)


def envelope(state, paths=None):
    return PatchEnvelope(schema_version=1, session_id=state.session_id,
                         task_id=state.task_id, iteration=state.iteration,
                         base_commit=state.last_accepted_commit, decision="CONTINUE",
                         summary="Fixture patch", artifact_type="unified_diff",
                         artifact_reference="change.patch", expected_files=paths or ["src/a.txt"])


def receive(context, patch=PATCH, paths=None):
    _, _, profile, state, artifacts, _ = context
    return artifacts.receive(envelope(state, paths), patch, profile.execution.max_patch_bytes)


def test_receipt_idempotency(context):
    _, _, _, state, store, _ = context
    first = receive(context)
    assert receive(context) == first
    with pytest.raises(ArtifactConflict):
        receive(context, PATCH.replace(b"candidate", b"different"))
    with pytest.raises(ArtifactConflict):
        store.receive(envelope(state.model_copy(update={"iteration": 2})), PATCH, 10000)
    reopened = ArtifactStore(store.path)
    reopened.initialize()
    assert reopened.get("s1", 1) == first


@pytest.mark.parametrize("patch,kind", [(PATCH, "M"), (ADD, "A"), (DELETE, "D")])
def test_parser(patch, kind):
    assert parse_patch(patch, 10000)[0].kind == kind


@pytest.mark.parametrize("patch", [
    PATCH.replace(b"src/a.txt", b"../a.txt"),
    PATCH.replace(b"src/a.txt", b"src/CON.txt"),
    PATCH.replace(b"src/a.txt", b"src/with space.txt"),
    PATCH.replace(b"@@ -1 +1 @@", b"@@ -2,2 +1 @@"),
    PATCH.replace(b"--- a/", b"old mode 100644\n--- a/"),
    PATCH.replace(b"\n", b"\r\n"),
    PATCH + PATCH,
    PATCH[:-1],
    b"GIT binary patch\n",
])
def test_invalid_patch(patch):
    with pytest.raises(ValueError):
        parse_patch(patch, 10000)


@pytest.mark.parametrize("path", [
    "src/.env", "src/.env.prod", "src/package.json", "src/conftest.py",
    "src/script.ps1", "src/.github/workflows/a.yml", "src/secret.pem", "other/a.txt",
    "src/private/data.txt",
])
def test_protected_scope(path):
    with pytest.raises(ValueError):
        validate_scope(path, ["src/"], ["src/private/*"])


@pytest.mark.parametrize("patch,paths", [
    (PATCH, ["src/a.txt"]), (ADD, ["src/new.txt"]), (DELETE, ["src/a.txt"]),
])
def test_apply_and_rollback(context, patch, paths):
    root, workspace, profile, state, store, engine = context
    receive(context, patch, paths)
    receipt = engine.apply(workspace, state, profile)
    assert receipt.status == "staged"
    assert receipt.tree
    assert git(root, "status", "--porcelain") == b""
    assert (root / "src" / "a.txt").read_text() == "original\n"
    with pytest.raises(RecoveryRequired):
        engine.apply(workspace, state, profile)
    rollback_state = state.model_copy(update={"state": "ROLLING_BACK", "pending_operation_id": "rollback1"})
    assert engine.rollback(workspace, rollback_state, profile).status == "rolled_back"
    assert (workspace.path / "src" / "a.txt").read_text() == "original\n"
    assert not (workspace.path / "src" / "new.txt").exists()
    assert engine.git.clean(workspace.path, include_ignored=True)


def test_checkpoint_accept(context):
    root, workspace, profile, state, _, engine = context
    receive(context)
    receipt = engine.apply(workspace, state, profile)
    accept_state = state.model_copy(update={"state": "ACCEPTING", "pending_operation_id": "accept1"})
    with pytest.raises(RecoveryRequired):
        engine.accept(workspace, accept_state, profile, verified_tree="a"*40)
    commit = engine.accept(workspace, accept_state, profile, verified_tree=receipt.tree)
    assert commit != workspace.original_commit
    assert engine.git.head(workspace.path) == commit
    assert engine.git.head(root) == workspace.original_commit
    assert engine.git.clean(workspace.path, include_ignored=True)
    assert (workspace.path / "src" / "a.txt").read_text() == "candidate\n"


def test_stale_and_mismatched_paths(context):
    _, workspace, profile, state, store, engine = context
    receive(context, paths=["src/other.txt"])
    with pytest.raises(ValueError):
        engine.apply(workspace, state.model_copy(update={"last_accepted_commit": "b"*40}), profile)
    with pytest.raises(ValueError):
        engine.apply(workspace, state, profile)
    assert engine.git.clean(workspace.path, include_ignored=True)


def test_failed_apply_check(context):
    _, workspace, profile, state, store, engine = context
    receive(context, PATCH.replace(b"-original", b"-not present"))
    with pytest.raises(GitError):
        engine.apply(workspace, state, profile)
    assert store.get("s1", 1).status == "rejected"
    assert engine.git.clean(workspace.path, include_ignored=True)


def test_ambiguous_rollback_preserves_manual_changes(context):
    _, workspace, profile, state, store, engine = context
    receive(context)
    engine.apply(workspace, state, profile)
    target = workspace.path / "src" / "a.txt"
    target.write_text("manual edit")
    rollback_state = state.model_copy(update={"state": "ROLLING_BACK", "pending_operation_id": "rollback1"})
    with pytest.raises(RecoveryRequired):
        engine.rollback(workspace, rollback_state, profile)
    assert target.read_text() == "manual edit"
    assert store.get("s1", 1).status == "staged"


def test_interrupted_receipt_not_replayed(context):
    _, workspace, profile, state, store, engine = context
    receive(context)
    store.transition("s1", 1, "received", "applying", "apply1")
    with pytest.raises(RecoveryRequired):
        engine.apply(workspace, state, profile)
    assert engine.git.clean(workspace.path, include_ignored=True)


def test_hidden_candidate_cannot_be_accepted(context):
    _, workspace, profile, state, store, engine = context
    receive(context)
    receipt = engine.apply(workspace, state, profile)
    git(workspace.path, "update-index", "--assume-unchanged", "src/a.txt")
    (workspace.path / "src/a.txt").write_text("hidden mutation")
    accept_state = state.model_copy(update={"state": "ACCEPTING", "pending_operation_id": "accept1"})
    with pytest.raises(RecoveryRequired):
        engine.accept(workspace, accept_state, profile, verified_tree=receipt.tree)
    assert store.get("s1", 1).status == "staged"
    assert engine.git.head(workspace.path) == state.last_accepted_commit


def test_receipt_read_does_not_reserve_writer_lock(context):
    import sqlite3
    from contextlib import closing
    _, _, _, state, store, _ = context
    first = receive(context)
    with closing(sqlite3.connect(store.path, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        try:
            writer.execute("UPDATE patch_receipts_v1 SET status='applying' WHERE session=? AND iteration=?",
                           (state.session_id, state.iteration))
            # The reader sees committed state while a separate writer holds
            # its reserved lock. No uncommitted evidence may escape.
            assert store.get(state.session_id, state.iteration) == first
        finally:
            writer.rollback()
    assert store.get(state.session_id, state.iteration) == first


def test_read_only_receipt_still_checks_digest(context):
    _, _, _, state, store, _ = context
    receive(context)
    with store._db() as writer:
        writer.execute("UPDATE patch_receipts_v1 SET payload=? WHERE session=? AND iteration=?",
                       (b"changed", state.session_id, state.iteration))
    with pytest.raises(ArtifactConflict, match="integrity mismatch"):
        store.get(state.session_id, state.iteration)
