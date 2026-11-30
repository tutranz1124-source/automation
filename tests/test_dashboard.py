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
