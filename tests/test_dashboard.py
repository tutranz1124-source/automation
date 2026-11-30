"""Boundary tests use a stub engine: no Git, project execution or real secrets."""
from types import SimpleNamespace
import pytest
from fastapi.testclient import TestClient

from automation.dashboard import create_app

TOKEN = "a" * 43
ORIGIN = "http://127.0.0.1:8765"
AUTH = {"Authorization": "Bearer " + TOKEN}
WRITE = {**AUTH, "Origin": ORIGIN}


@pytest.fixture
def client():
    engine = SimpleNamespace(
        store=SimpleNamespace(list_sessions=lambda limit: []),
        pause=lambda session: None, resume=lambda session: None,
        cancel_waiting=lambda session: None,
        release=lambda session, confirmed: "automation/test" if confirmed else None,
    )
    app = create_app(engine, token=TOKEN)
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 12345)) as c:
        yield c


def test_token_required(client):
    assert client.get("/api/health").status_code == 401
    assert client.get("/api/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/health", headers=AUTH).json()["sandbox_available"] is False


def test_bootstrap_and_headers(client):
    response = client.get("/")
    assert response.status_code == 200
    assert TOKEN not in response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "script-src 'self'" in response.headers["Content-Security-Policy"]
    assert client.get("/api/sessions", headers=AUTH).json() == []


def test_host_rejected(client):
    response = client.get("/api/health", headers={**AUTH, "Host": "attacker.invalid"})
    assert response.status_code == 403


def test_origin_rejected(client):
    for origin in (None, "null", "https://attacker.invalid"):
        headers = dict(AUTH)
        if origin is not None:
            headers["Origin"] = origin
        assert client.post("/api/sessions", headers=headers, json={}).status_code == 403


def test_invalid_json_and_no_leak(client):
    response = client.post("/api/sessions", headers=WRITE, json={"secret": "PRIVATE"})
    assert response.status_code == 422
    assert "PRIVATE" not in response.text
    response = client.post("/api/sessions", headers=WRITE, content=b"abc")
    assert response.status_code == 415


def test_body_size(client):
    response = client.post("/api/sessions", headers={**WRITE, "Content-Type": "application/json"},
                           content=b" " * (256 * 1024 + 1))
    assert response.status_code == 413


def test_release_explicit_confirmation(client):
    session = "a" * 32
    url = f"/api/sessions/{session}/control/release"
    assert client.post(url, headers=WRITE, json={}).status_code == 422
    response = client.post(url, headers=WRITE, json={"confirm": True})
    assert response.json()["retained_branch"] == "automation/test"


def test_reject_remote_peer():
    app = create_app(SimpleNamespace(), token=TOKEN)
    with TestClient(app, base_url=ORIGIN, client=("192.0.2.1", 12345)) as c:
        assert c.get("/api/health", headers=AUTH).status_code == 403

def test_ui_assets(client):
    for path, kind in (("/bootstrap.js", "application/javascript"), ("/workbench.css", "text/css")):
        response = client.get(path)
        assert response.status_code == 200
        assert kind in response.headers["content-type"]
        assert TOKEN not in response.text
    page = client.get("/").text
    for field in ("new-session", "start-approval", "submit-approval", "preview-patch", "feedback-output"):
        assert f'id="{field}"' in page
    assert client.get("/web/../dashboard.py").status_code == 404


def test_submit_revision_is_authoritative():
    from automation.config import load_profile, profile_digest
    from pathlib import Path
    profile = load_profile(Path(__file__).resolve().parents[1] / "config/example.yaml")
    session = "a" * 32
    calls = []

    def submit(*args, **kwargs):
        calls.append(kwargs["expected_revision"])
        raise ValueError("Session revision changed")

    engine = SimpleNamespace(store=SimpleNamespace(get_profile=lambda s: profile),
                             approve=lambda s, confirmed: object(), submit=submit)
    body = {"envelope": {"schema_version": 1, "session_id": session, "task_id": "task",
            "iteration": 1, "base_commit": "b"*40, "decision": "DONE", "summary": "done",
            "artifact_type": "none", "artifact_reference": None, "expected_files": []},
            "approve_trusted": True, "approved_profile_digest": profile_digest(profile)}
    with TestClient(create_app(engine, token=TOKEN), base_url=ORIGIN,
                    client=("127.0.0.1", 12345)) as c:
        url = f"/api/sessions/{session}/submit"
        assert c.post(url, headers=WRITE, json=body).status_code == 422
        assert calls == []
        assert c.post(url, headers=WRITE, json={**body, "expected_revision": 3}).status_code == 422
        assert calls == [3]


def test_automation_disabled_by_default(client):
    assert client.get("/api/automation", headers=AUTH).json() == {"enabled": False, "active": None}
    url = "/api/sessions/" + "a"*32 + "/automation/preview"
    assert client.post(url, headers=WRITE, json={"include": []}).status_code == 409
    assert client.post(url, headers=AUTH, json={"include": []}).status_code == 403
    assert client.get("/api/automation").status_code == 401


def test_automation_requires_server_attestation():
    app = create_app(SimpleNamespace(), token=TOKEN, codex_transport=object())
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 12345)) as c:
        assert c.get("/api/automation", headers=AUTH).json()["enabled"] is False


def test_duplicate_json_keys_rejected_at_http_boundary(client):
    url = "/api/sessions/" + "a"*32 + "/control/release"
    headers = {**WRITE, "Content-Type": "application/json"}
    assert client.post(url, headers=headers, content=b'{"confirm":false,"confirm":true}').status_code == 422
    assert client.post(url, headers=WRITE, json={"confirm": False}).status_code == 409


def test_simplified_workflow_markup(client):
    from html.parser import HTMLParser

    class Elements(HTMLParser):
        def __init__(self):
            super().__init__()
            self.ids = {}

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if "id" in attrs:
                assert attrs["id"] not in self.ids
                self.ids[attrs["id"]] = (tag, attrs)

    parser = Elements()
    parser.feed(client.get("/").text)
    ids = parser.ids
    assert ids["mode-manual"][1]["aria-pressed"] == "true"
    assert "disabled" in ids["mode-codex"][1]
    assert "hidden" in ids["codex-workflow"][1]
    assert "hidden" in ids["global-stop"][1]
    assert ids["activity-details"][0] == "details"
    assert ids["attempt-details"][0] == "details"
    assert ids["context-settings"][0] == "details"
    assert "open" not in ids["context-settings"][1]
    assert "hidden" in ids["workflow-settings"][1]
    assert "hidden" in ids["manual-workflow"][1]
    assert ids["feedback-raw"][0] == "details"
    assert ids["progress"][1]["aria-label"] == "Iteration budget used"
    assert "reuse-profile" in ids
    assert "hidden" in ids["retry-session"][1]
    assert "hidden" in ids["waiting-hint"][1]
    for approval in ("start-approval", "submit-approval",
                     "batch-provider-approval", "batch-trusted-approval"):
        assert "checked" not in ids[approval][1]


def test_profile_validation_without_project_access(client):
    from automation.config import load_profile, profile_digest
    from pathlib import Path
    profile = load_profile(Path(__file__).resolve().parents[1] / "config/example.yaml")
    url = "/api/profile/validate"
    response = client.post(url, headers=WRITE, json=profile.model_dump(mode="json"))
    assert response.status_code == 200
    assert response.json() == {"profile": profile.model_dump(mode="json"),
                               "digest": profile_digest(profile)}
    assert client.post(url, headers=AUTH, json=profile.model_dump(mode="json")).status_code == 403
    assert client.post(url, headers={"Origin": ORIGIN}, json=profile.model_dump(mode="json")).status_code == 401
    raw = profile.model_dump_json().replace('"schema_version":1', '"schema_version":1,"schema_version":1', 1)
    assert client.post(url, headers={**WRITE, "Content-Type": "application/json"}, content=raw).status_code == 422
    assert client.post(url, headers=WRITE, json={"project": {"root": "PRIVATE"}}).status_code == 422
    assert client.post(url, headers={**WRITE, "Content-Type": "application/json"}, content=b" " * (128 * 1024 + 1)).status_code == 413


def test_reconcile_requires_explicit_confirmation_and_revision():
    from automation.store import StateConflict
    calls = []

    def reconcile(session, *, confirmed, expected_revision):
        calls.append((session, confirmed, expected_revision))
        raise StateConflict("Stale")

    engine = SimpleNamespace(reconcile=reconcile)
    session = "a"*32
    url = f"/api/sessions/{session}/control/reconcile"
    with TestClient(create_app(engine, token=TOKEN), base_url=ORIGIN,
                    client=("127.0.0.1", 12345)) as c:
        assert c.post(url, headers=WRITE, json={"confirm": True}).status_code == 422
        assert c.post(url, headers=WRITE, json={"confirm": False, "expected_revision": 2}).status_code == 409
        assert c.post(url, headers=AUTH, json={"confirm": True, "expected_revision": 2}).status_code == 403
        assert calls == []
        assert c.post(url, headers=WRITE, json={"confirm": True, "expected_revision": 2}).status_code == 409
        assert calls == [(session, True, 2)]


def test_manual_response_preview_is_read_only():
    from automation.config import load_profile, profile_digest
    from pathlib import Path
    profile = load_profile(Path(__file__).resolve().parents[1] / "config/example.yaml")
    session = "a"*32
    state = SimpleNamespace(session_id=session, task_id="task", iteration=0,
                            last_accepted_commit="b"*40, state="WAITING_FOR_PROVIDER",
                            pending_operation_id=None, revision=3)
    engine = SimpleNamespace(store=SimpleNamespace(get=lambda s: state, get_profile=lambda s: profile))
    envelope = {"schema_version": 1, "session_id": session, "task_id": "task",
                "iteration": 1, "base_commit": "b"*40, "decision": "DONE", "summary": "done",
                "artifact_type": "none", "artifact_reference": None, "expected_files": []}
    url = f"/api/sessions/{session}/response/preview"
    with TestClient(create_app(engine, token=TOKEN), base_url=ORIGIN,
                    client=("127.0.0.1", 12345)) as c:
        expected = {"envelope": envelope, "patch": None, "revision": 3,
                    "profile_digest": profile_digest(profile)}
        assert c.post(url, headers=WRITE, json=envelope).json() == expected
        assert c.post(url+"?bundle=true", headers=WRITE, json={"envelope": envelope, "patch": None}).json() == expected
        assert c.post(url, headers=AUTH, json=envelope).status_code == 403
        assert c.post(url, headers=WRITE, json={**envelope, "iteration": 2}).status_code == 422
        raw = '{"envelope":'+__import__("json").dumps(envelope)+',"patch":null,"patch":null}'
        assert c.post(url+"?bundle=true", headers={**WRITE, "Content-Type": "application/json"}, content=raw).status_code == 422
        patch = "diff --git a/src/a.txt b/src/a.txt\n--- a/src/a.txt\n+++ b/src/a.txt\n@@ -1 +1 @@\n-old\n+new\n"
        patched = {**envelope, "artifact_type": "unified_diff",
                   "artifact_reference": "change.patch", "expected_files": ["src/a.txt"]}
        result = c.post(url+"?bundle=true", headers=WRITE, json={"envelope": patched, "patch": patch})
        assert result.status_code == 200
        assert result.json()["patch"] == patch
        assert c.post(url+"?bundle=true", headers=WRITE, json={"envelope": {**patched, "expected_files": ["src/b.txt"]}, "patch": patch}).status_code == 422
        assert c.post(url, headers=WRITE, json={**patched, "expected_files": ["src/.env"]}).status_code == 422
        assert c.post(url+"?bundle=true", headers=WRITE, json={"envelope": patched, "patch": "not a patch"}).status_code == 422


def test_body_validation_uses_worker_thread():
    import asyncio
    import threading
    from automation.dashboard import _body

    from starlette.datastructures import Headers

    class Request:
        headers = Headers({"content-type": "application/json"})

        async def stream(self):
            yield b'{"sample":true}'

    class Model:
        @staticmethod
        def model_validate(value):
            return value, threading.get_ident()

    async def check():
        event_loop_thread = threading.get_ident()
        value, worker_thread = await _body(Request(), Model, 1024)
        assert value == {"sample": True}
        assert worker_thread != event_loop_thread

    asyncio.run(check())


def test_safe_error_categories_at_api_boundary():
    from automation.git import GitError
    from automation.patch_engine import RecoveryRequired
    from automation.codex_provider import ProviderUncertain
    from automation.session_lock import SessionBusy
    from automation.store import StateConflict
    from automation.verification import ExecutionBlocked
    from automation.workspace import WorkspaceError
    from automation.artifacts import ArtifactConflict
    import sqlite3

    cases = [(GitError, "GIT_ERROR", 409), (RecoveryRequired, "RECOVERY_REQUIRED", 409),
             (ProviderUncertain, "PROVIDER_UNCERTAIN", 409), (SessionBusy, "SESSION_BUSY", 409),
             (StateConflict, "STATE_CONFLICT", 409), (ExecutionBlocked, "EXECUTION_BLOCKED", 409),
             (WorkspaceError, "WORKSPACE_ERROR", 409), (ArtifactConflict, "ARTIFACT_CONFLICT", 409),
             (sqlite3.OperationalError, "DATABASE_ERROR", 500), (ValueError, "INVALID_INPUT", 422),
             (OSError, "LOCAL_IO_ERROR", 500), (RuntimeError, "LOCAL_ERROR", 500)]
    for kind, code, status in cases:
        def fail(session):
            raise kind("PRIVATE path and token")
        engine = SimpleNamespace(store=SimpleNamespace(get=fail))
        with TestClient(create_app(engine, token=TOKEN), base_url=ORIGIN,
                        client=("127.0.0.1", 12345)) as c:
            result = c.get("/api/sessions/" + "a"*32, headers=AUTH)
            assert result.status_code == status
            assert result.json()["detail"].startswith(f"[{code}]")
            assert "PRIVATE" not in result.text


def test_invalid_query_parameters_do_not_echo_input(client):
    response = client.get("/api/sessions?limit=PRIVATE_VALUE", headers=AUTH)
    assert response.status_code == 422
    assert "PRIVATE_VALUE" not in response.text
    assert response.json()["detail"].startswith("[INVALID_INPUT]")
    assert response.headers["Cache-Control"] == "no-store"


def test_prompt_returns_snapshot_binding(monkeypatch):
    from automation import dashboard
    session = "a"*32
    snapshot = SimpleNamespace(revision=4, profile_digest="b"*64)
    monkeypatch.setattr(dashboard, "prepare_prompt_snapshot",
                        lambda engine, session, include, bundle=False, diagnostic_note="", compact=False: (snapshot, "fixture"))
    with TestClient(create_app(SimpleNamespace(), token=TOKEN), base_url=ORIGIN,
                    client=("127.0.0.1", 12345)) as c:
        result = c.post(f"/api/sessions/{session}/prompt", headers=WRITE, json={"include":[]})
        assert result.status_code == 200
        assert result.json() == {"prompt":"fixture", "revision":4, "profile_digest":"b"*64}


def test_recent_project_profiles_require_auth_and_return_only_settings():
    session = "a"*32
    row = {"session_id": session, "name": "Example", "root": "C:/Example", "digest": "b"*64}
    settings = {"profile": {"verification": {"mode":"blocked"}}, "source_digest":"b"*64}
    engine = SimpleNamespace(store=SimpleNamespace(recent_project_profiles=lambda: [row],
                             reusable_profile=lambda s: settings))
    with TestClient(create_app(engine, token=TOKEN), base_url=ORIGIN,
                    client=("127.0.0.1", 12345)) as c:
        assert c.get("/api/profiles/recent").status_code == 401
        assert c.get("/api/profiles/recent/"+session).status_code == 401
        assert c.get("/api/profiles/recent", headers=AUTH).json() == [row]
        assert c.get("/api/profiles/recent/"+session, headers=AUTH).json() == settings
        assert c.get("/api/profiles/recent/not-a-session", headers=AUTH).status_code == 404


def test_context_suggestion_endpoint_auth_and_origin(monkeypatch):
    from automation import dashboard
    monkeypatch.setattr(dashboard, "suggest_context", lambda engine, session: {"files":[]})
    with TestClient(create_app(SimpleNamespace(), token=TOKEN), base_url=ORIGIN,
                    client=("127.0.0.1", 12345)) as c:
        url = "/api/sessions/" + "a"*32 + "/context/suggest"
        assert c.post(url, headers=WRITE, json={}).json() == {"files":[]}
        assert c.post(url, headers=AUTH, json={}).status_code == 403
        assert c.post(url, headers={"Origin":ORIGIN}, json={}).status_code == 401
        assert c.post(url, headers=WRITE, json={"unexpected":True}).status_code == 422


def test_local_diagnostics_requires_token(monkeypatch):
    from automation import dashboard
    monkeypatch.setattr(dashboard, "local_diagnostics", lambda engine, session, iteration: {"iteration": iteration})
    with TestClient(create_app(SimpleNamespace(), token=TOKEN), base_url=ORIGIN,
                    client=("127.0.0.1", 12345)) as c:
        url = "/api/sessions/" + "a"*32 + "/diagnostics/1"
        assert c.get(url).status_code == 401
        assert c.get(url, headers=AUTH).json() == {"iteration":1}
        assert c.get(url, headers={**AUTH,"Host":"attacker.invalid"}).status_code == 403


def test_handoff_endpoint_requires_local_token(monkeypatch):
    from automation import dashboard
    monkeypatch.setattr(dashboard, "export_handoff", lambda engine, session: {"session_id":session,"patch":"fixture"})
    with TestClient(create_app(SimpleNamespace(), token=TOKEN), base_url=ORIGIN,
                    client=("127.0.0.1", 12345)) as c:
        url = "/api/sessions/" + "a"*32 + "/handoff"
        assert c.get(url).status_code == 401
        result = c.get(url, headers=AUTH)
        assert result.json() == {"session_id":"a"*32,"patch":"fixture"}
        assert result.headers["Cache-Control"] == "no-store"


def test_ide_location_requires_local_token(monkeypatch):
    from automation import dashboard
    monkeypatch.setattr(dashboard, "workspace_location", lambda engine, session: {"session_id":session})
    with TestClient(create_app(SimpleNamespace(), token=TOKEN), base_url=ORIGIN,
                    client=("127.0.0.1", 12345)) as c:
        url = "/api/sessions/" + "a"*32 + "/workspace-location"
        assert c.get(url).status_code == 401
        assert c.get(url, headers=AUTH).json() == {"session_id":"a"*32}
        assert c.get(url, headers={**AUTH,"Host":"attacker.invalid"}).status_code == 403


def test_storage_inventory_endpoint_is_private(monkeypatch, tmp_path):
    from automation import dashboard
    monkeypatch.setattr(dashboard, "storage_inventory", lambda root: {"total_bytes": 10})
    engine = SimpleNamespace(store=SimpleNamespace(path=tmp_path / "state.sqlite3"))
    with TestClient(create_app(engine, token=TOKEN), base_url=ORIGIN,
                    client=("127.0.0.1", 12345)) as c:
        assert c.get("/api/storage").status_code == 401
        assert c.get("/api/storage", headers=AUTH).json() == {"total_bytes":10}
        assert c.get("/api/storage", headers={**AUTH,"Host":"attacker.invalid"}).status_code == 403


@pytest.mark.parametrize("headers", [
    {"Origin": "https://other.invalid"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
])
def test_cross_origin_read_rejected_even_with_token(client, headers):
    assert client.get("/api/health", headers={**AUTH, **headers}).status_code == 403


def test_same_origin_browser_metadata_allowed(client):
    assert client.get("/api/health", headers={**AUTH, "Sec-Fetch-Site": "same-origin"}).status_code == 200


def test_ambiguous_content_type_rejected(client):
    headers = list(WRITE.items()) + [("Content-Type", "application/json"),
                                     ("Content-Type", "text/plain")]
    response = client.post("/api/sessions/" + "a"*32 + "/control/release",
                           headers=headers, content=b'{"confirm":true}')
    assert response.status_code == 415


def test_ambiguous_request_framing_rejected(client):
    response = client.post("/api/sessions/" + "a"*32 + "/control/release",
                           headers={**WRITE, "Content-Type": "application/json",
                                    "Content-Length": "16", "Transfer-Encoding": "chunked"},
                           content=b'{"confirm":true}')
    assert response.status_code == 400
