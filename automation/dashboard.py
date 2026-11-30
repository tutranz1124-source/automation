"""Loopback-only dashboard API. The browser is a client of the local engine.

A per-process bearer capability is required for every API request, and writes
also require the exact local Origin. No CORS, cookies, or remote provider calls.
"""
import base64
import binascii
import hmac
import json
import logging
from pathlib import Path
import re
import secrets
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from .config import profile_digest
from .contracts import Contract, PatchEnvelope, ProjectProfile
from .feedback import provider_feedback
from .manual_bridge import MAX_CONTEXT_FILES, prepare_prompt
from .orchestrator import SessionBusy
from .patch_engine import RecoveryRequired
from .verification import ExecutionBlocked

LOG = logging.getLogger(__name__)
MAX_JSON_BYTES = 24 * 1024 * 1024
_ID = re.compile(r"[0-9a-f]{32}")


class StartRequest(Contract):
    profile: ProjectProfile
    task: Annotated[str, Field(min_length=1, max_length=16000)]
    approve_trusted: bool


class PromptRequest(Contract):
    include: Annotated[list[str], Field(max_length=MAX_CONTEXT_FILES)] = []


class SubmitRequest(Contract):
    envelope: PatchEnvelope
    patch_base64: str | None = None
    approve_trusted: bool
    # Approval is bound to the exact profile displayed by the local client.
    approved_profile_digest: str


class ReleaseRequest(Contract):
    confirm: bool


async def _body(request: Request, model, limit=MAX_JSON_BYTES):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Expected application/json")
    raw = bytearray()
    async for chunk in request.stream():
        if len(chunk) > limit - len(raw):
            raise HTTPException(413, "Request too large")
        raw.extend(chunk)
    try:
        return model.model_validate_json(bytes(raw))
    except (ValidationError, ValueError, RecursionError):
        # Validation errors may contain actual source code, tokens or paths.
        raise HTTPException(422, "Invalid request") from None


def _session(value):
    if not _ID.fullmatch(value):
        raise HTTPException(404, "Session not found")
    return value


async def _call(fn, *args, **kwargs):
    try:
        return await run_in_threadpool(fn, *args, **kwargs)
    except KeyError:
        raise HTTPException(404, "Local record not found") from None
    except (SessionBusy, RecoveryRequired, ExecutionBlocked):
        raise HTTPException(409, "Operation blocked; inspect local session") from None
    except (ValueError, ValidationError):
        raise HTTPException(422, "Operation rejected; check inputs and session state") from None
    except Exception as exc:
        LOG.error("Dashboard operation failed (%s)", type(exc).__name__)
        raise HTTPException(500, "Local operation failed; inspect session") from None


def _dump(model):
    return model.model_dump(mode="json")


def create_app(engine, *, port: int = 8765, token: str | None = None) -> FastAPI:
    if not 1024 <= port <= 65535:
        raise ValueError("Choose a local port between 1024 and 65535")
    token = token or secrets.token_urlsafe(32)
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
        raise ValueError("Invalid dashboard token")
    host = f"127.0.0.1:{port}"
    origin = "http://" + host
    app = FastAPI(title="Local Automation Workbench", docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.launch_url = origin + "/#token=" + token

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        # Ignore forwarded headers; the launcher disables proxy header handling.
        if request.headers.getlist("host") != [host]:
            response = JSONResponse({"detail": "Invalid Host"}, status_code=403)
        elif request.client is None or request.client.host != "127.0.0.1":
            response = JSONResponse({"detail": "Loopback only"}, status_code=403)
        elif request.method not in {"GET", "POST"}:
            response = JSONResponse({"detail": "Method not allowed"}, status_code=405)
        elif request.method == "POST" and request.headers.getlist("origin") != [origin]:
            response = JSONResponse({"detail": "Invalid Origin"}, status_code=403)
        elif request.headers.get("content-encoding", "identity").lower() != "identity":
            response = JSONResponse({"detail": "Unsupported content encoding"}, status_code=415)
        else:
            length = request.headers.getlist("content-length")
            if length and (len(length) != 1 or not re.fullmatch(r"[0-9]{1,10}", length[0])
                           or int(length[0]) > MAX_JSON_BYTES):
                response = JSONResponse({"detail": "Invalid request size"}, status_code=413)
            else:
                response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        )
        return response

    async def authorize(request: Request):
        values = request.headers.getlist("authorization")
        if len(values) != 1 or not hmac.compare_digest(
            values[0].encode("utf-8"), ("Bearer " + token).encode("ascii")
        ):
            raise HTTPException(401, "Local dashboard token required")

    auth = [Depends(authorize)]

    @app.get("/", response_class=HTMLResponse)
    async def home():
        return """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Automation Workbench</title><script src="/bootstrap.js" defer></script></head>
<body><main><h1>Automation Workbench</h1><p>Experimental local dashboard API.</p>
<p id="status" role="status">Connecting…</p><pre id="sessions"></pre>
<p>Use the CLI for task execution until the full dashboard is available.</p>
</main></body></html>"""

    @app.get("/bootstrap.js")
    async def bootstrap():
        from fastapi.responses import Response
        return Response("""'use strict';
const fragment = new URLSearchParams(location.hash.slice(1));
const token = fragment.get('token');
history.replaceState(null, '', location.pathname);
const status = document.getElementById('status');
if (!token) { status.textContent = 'Open the private launch URL from your terminal.'; }
else { fetch('/api/sessions', {headers: {Authorization: 'Bearer ' + token}})
 .then(r => {if (!r.ok) throw Error('Request rejected'); return r.json();})
 .then(rows => {status.textContent = 'Connected to local runtime';
 document.getElementById('sessions').textContent = JSON.stringify(rows, null, 2);})
 .catch(() => {status.textContent = 'Unable to connect. Reopen the launch URL.';}); }
""", media_type="application/javascript")

    @app.get("/api/health", dependencies=auth)
    async def health():
        return {"status": "ready", "provider": "manual_bridge",
                "sandbox_available": False, "experimental": True}

    @app.get("/api/sessions", dependencies=auth)
    async def sessions(limit: int = 100):
        rows = await _call(engine.store.list_sessions, limit=limit)
        return [_dump(row) for row in rows]

    @app.get("/api/sessions/{session_id}", dependencies=auth)
    async def status(session_id: str):
        return _dump(await _call(engine.store.get, _session(session_id)))

    @app.get("/api/sessions/{session_id}/profile", dependencies=auth)
    async def profile(session_id: str):
        value = await _call(engine.store.get_profile, _session(session_id))
        return {"profile": _dump(value), "digest": profile_digest(value)}

    @app.get("/api/sessions/{session_id}/inspect", dependencies=auth)
    async def inspect(session_id: str):
        return await _call(engine.inspect, _session(session_id))

    @app.get("/api/sessions/{session_id}/feedback/{iteration}", dependencies=auth)
    async def feedback(session_id: str, iteration: int):
        report = await _call(engine.store.get_report, _session(session_id), iteration)
        return json.loads(provider_feedback(report))

    @app.post("/api/sessions", dependencies=auth)
    async def start(request: Request):
        body = await _body(request, StartRequest, 256 * 1024)
        if not body.approve_trusted:
            raise HTTPException(409, "Explicit local approval required")
        if not body.task.strip():
            raise HTTPException(422, "Task is required")
        state = await _call(engine.start, body.profile, confirmed=True, task_text=body.task)
        return _dump(state)

    @app.post("/api/sessions/{session_id}/prompt", dependencies=auth)
    async def prompt(session_id: str, request: Request):
        body = await _body(request, PromptRequest, 32 * 1024)
        return {"prompt": await _call(prepare_prompt, engine, _session(session_id), body.include)}

    @app.post("/api/sessions/{session_id}/submit", dependencies=auth)
    async def submit(session_id: str, request: Request):
        session_id = _session(session_id)
        body = await _body(request, SubmitRequest)
        if not body.approve_trusted:
            raise HTTPException(409, "Explicit local approval required")
        profile = await _call(engine.store.get_profile, session_id)
        if not hmac.compare_digest(body.approved_profile_digest.encode("utf-8"),
                                   profile_digest(profile).encode("ascii")):
            raise HTTPException(409, "Approved profile differs from current profile")
        patch = None
        if body.patch_base64 is not None:
            limit = profile.execution.max_patch_bytes
            if len(body.patch_base64) > ((limit + 2) // 3) * 4:
                raise HTTPException(413, "Patch too large")
            try:
                patch = base64.b64decode(body.patch_base64, validate=True)
            except (ValueError, binascii.Error):
                raise HTTPException(422, "Invalid patch encoding") from None
            if len(patch) > limit:
                raise HTTPException(413, "Patch too large")
        if (body.envelope.artifact_type == "none") != (patch is None):
            raise HTTPException(422, "Artifact payload mismatch")
        approval = await _call(engine.approve, session_id, confirmed=True)
        state, report = await _call(engine.submit, session_id, body.envelope, patch, approval)
        return {"state": _dump(state), "feedback": json.loads(provider_feedback(report))}

    @app.post("/api/sessions/{session_id}/control/{action}", dependencies=auth)
    async def control(session_id: str, action: str, request: Request):
        session_id = _session(session_id)
        if action == "release":
            body = await _body(request, ReleaseRequest, 1024)
            branch = await _call(engine.release, session_id, confirmed=body.confirm)
            return {"released": True, "retained_branch": branch}
        operations = {"pause": engine.pause, "resume": engine.resume, "cancel": engine.cancel_waiting}
        if action not in operations:
            raise HTTPException(404, "Unknown action")
        # Controls require an empty JSON object; reject extra fields.
        await _body(request, Contract, 1024)
        return _dump(await _call(operations[action], session_id))

    return app


def serve(engine, port: int = 8765):
    import uvicorn
    app = create_app(engine, port=port)
    print("Private local dashboard URL (do not share): " + app.state.launch_url, flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, proxy_headers=False,
                access_log=False, workers=1, log_level="warning")
