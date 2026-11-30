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
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from .config import profile_digest
from .json_boundary import decode_json_object
from .store import StateConflict
from .contracts import Contract, PatchEnvelope, ProjectProfile
from .feedback import provider_feedback
from .manual_bridge import MAX_CONTEXT_FILES, MAX_ENVELOPE_BYTES, prepare_prompt_snapshot
from .providers import StructuredJSONCodec, MAX_BUNDLE_BYTES, _assert_binding
from .patches import parse_patch, validate_scope
from .batch_control import BatchController
from .diagnostics import diagnose_error
from .context_suggestions import suggest_context
from .local_diagnostics import local_diagnostics
from .handoff import export_handoff
from .ide import workspace_location
from .storage import storage_inventory

LOG = logging.getLogger(__name__)
MAX_JSON_BYTES = 24 * 1024 * 1024
_ID = re.compile(r"[0-9a-f]{32}")


class StartRequest(Contract):
    profile: ProjectProfile
    task: Annotated[str, Field(min_length=1, max_length=16000)]
    approve_trusted: bool


class PromptRequest(Contract):
    include: Annotated[list[str], Field(max_length=MAX_CONTEXT_FILES)] = []


class ManualPromptRequest(PromptRequest):
    bundle: bool = False
    compact: bool = False
    diagnostic_note: Annotated[str, Field(max_length=2000)] = ""


class SubmitRequest(Contract):
    envelope: PatchEnvelope
    patch_base64: str | None = None
    approve_trusted: bool
    # Approval is bound to the exact profile displayed by the local client.
    approved_profile_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    expected_revision: Annotated[int, Field(ge=0)]


class BatchPreviewRequest(PromptRequest):
    diagnostic_note: Annotated[str, Field(max_length=2000)] = ""


class BatchRequest(BatchPreviewRequest):
    max_calls: Annotated[int, Field(ge=1, le=10)]
    expected_revision: Annotated[int, Field(ge=0)]
    approved_profile_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    reviewed_prompt_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    approve_provider: bool
    approve_trusted: bool


class StopRequest(Contract):
    job_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class ReleaseRequest(Contract):
    confirm: bool


class ReconcileRequest(ReleaseRequest):
    expected_revision: Annotated[int, Field(ge=0)]


async def _raw_json(request: Request, limit):
    types = request.headers.getlist("content-type")
    if len(types) != 1 or types[0].split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Expected application/json")
    raw = bytearray()
    async for chunk in request.stream():
        if len(chunk) > limit - len(raw):
            raise HTTPException(413, "Request too large")
        raw.extend(chunk)
    return bytes(raw)


async def _body(request: Request, model, limit=MAX_JSON_BYTES):
    raw = await _raw_json(request, limit)
    try:
        # Large patch bodies must not monopolize the async request loop.
        return await run_in_threadpool(lambda: model.model_validate(decode_json_object(raw)))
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
    except Exception as exc:
        diagnostic = diagnose_error(exc)
        if diagnostic.status >= 500:
            LOG.error("Dashboard operation failed (%s)", diagnostic.code)
        raise HTTPException(diagnostic.status, diagnostic.text()) from None


def _dump(model):
    return model.model_dump(mode="json")


def create_app(engine, *, port: int = 8765, token: str | None = None,
               codex_transport=None, provider_tested: bool = False) -> FastAPI:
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
    batches = BatchController(engine, codex_transport if provider_tested is True else None)

    @app.exception_handler(RequestValidationError)
    async def invalid_parameters(request: Request, exc: RequestValidationError):
        # FastAPI's default error details can echo untrusted parameter values.
        return JSONResponse({"detail": "[INVALID_INPUT] Invalid request parameters."}, status_code=422)

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        # Ignore forwarded headers; the launcher disables proxy header handling.
        if request.headers.getlist("host") != [host]:
            response = JSONResponse({"detail": "Invalid Host"}, status_code=403)
        elif request.client is None or request.client.host != "127.0.0.1":
            response = JSONResponse({"detail": "Loopback only"}, status_code=403)
        elif request.method not in {"GET", "POST"}:
            response = JSONResponse({"detail": "Method not allowed"}, status_code=405)
        elif (request.method == "POST" or request.headers.getlist("origin")) and request.headers.getlist("origin") != [origin]:
            response = JSONResponse({"detail": "Invalid Origin"}, status_code=403)
        elif request.headers.getlist("sec-fetch-site") not in ([], ["same-origin"], ["none"]):
            response = JSONResponse({"detail": "Cross-origin request refused"}, status_code=403)
        elif request.headers.getlist("content-encoding") not in ([], ["identity"]):
            response = JSONResponse({"detail": "Unsupported content encoding"}, status_code=415)
        else:
            length = request.headers.getlist("content-length")
            if length and request.headers.getlist("transfer-encoding"):
                response = JSONResponse({"detail": "Ambiguous request framing"}, status_code=400)
            elif length and (len(length) != 1 or not re.fullmatch(r"[0-9]{1,10}", length[0])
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

    assets = Path(__file__).resolve().parent / "web"

    @app.get("/", response_class=HTMLResponse)
    async def home():
        return HTMLResponse((assets / "index.html").read_text(encoding="utf-8"))

    @app.get("/bootstrap.js")
    async def bootstrap():
        from fastapi.responses import Response
        return Response((assets / "bootstrap.js").read_bytes(), media_type="application/javascript")

    @app.get("/workbench.css")
    async def stylesheet():
        from fastapi.responses import Response
        return Response((assets / "workbench.css").read_bytes(), media_type="text/css")

    @app.get("/api/health", dependencies=auth)
    async def health():
        return {"status": "ready", "provider": "manual_bridge",
                "sandbox_available": False, "experimental": True,
                "automation_enabled": batches.enabled}

    @app.get("/api/automation", dependencies=auth)
    async def automation_status():
        return batches.status()

    @app.post("/api/sessions/{session_id}/automation/preview", dependencies=auth)
    async def automation_preview(session_id: str, request: Request):
        body = await _body(request, BatchPreviewRequest, 32 * 1024)
        return await _call(batches.preview, _session(session_id), body.include, body.diagnostic_note)

    @app.post("/api/sessions/{session_id}/automation/run", dependencies=auth)
    async def automation_run(session_id: str, request: Request):
        body = await _body(request, BatchRequest, 32 * 1024)
        return await _call(batches.run, _session(session_id), **body.model_dump())

    @app.post("/api/sessions/{session_id}/automation/stop", dependencies=auth)
    async def automation_stop(session_id: str, request: Request):
        body = await _body(request, StopRequest, 1024)
        return await _call(batches.stop, _session(session_id), body.job_id)

    @app.get("/api/storage", dependencies=auth)
    async def storage():
        return await _call(storage_inventory, engine.store.path.parent)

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
        task = await _call(engine.store.get_task, _session(session_id))
        return {"profile": _dump(value), "digest": profile_digest(value), "task": task}

    @app.get("/api/sessions/{session_id}/provider-attempts", dependencies=auth)
    async def provider_attempts(session_id: str):
        from .codex_provider import AttemptLedger
        session_id = _session(session_id)
        await _call(engine.store.get, session_id)
        ledger = await _call(AttemptLedger, engine.store)
        return await _call(ledger.history, session_id)

    @app.get("/api/sessions/{session_id}/inspect", dependencies=auth)
    async def inspect(session_id: str):
        return await _call(engine.inspect, _session(session_id))

    @app.get("/api/sessions/{session_id}/feedback/{iteration}", dependencies=auth)
    async def feedback(session_id: str, iteration: int):
        report = await _call(engine.store.get_report, _session(session_id), iteration)
        return json.loads(provider_feedback(report))

    @app.get("/api/sessions/{session_id}/workspace-location", dependencies=auth)
    async def ide_location(session_id: str):
        return await _call(workspace_location, engine, _session(session_id))

    @app.get("/api/sessions/{session_id}/handoff", dependencies=auth)
    async def handoff(session_id: str):
        return await _call(export_handoff, engine, _session(session_id))

    @app.get("/api/sessions/{session_id}/diagnostics/{iteration}", dependencies=auth)
    async def diagnostics(session_id: str, iteration: int):
        return await _call(local_diagnostics, engine, _session(session_id), iteration)

    @app.get("/api/profiles/recent", dependencies=auth)
    async def recent_profiles():
        return await _call(engine.store.recent_project_profiles)

    @app.get("/api/profiles/recent/{session_id}", dependencies=auth)
    async def reusable_profile(session_id: str):
        return await _call(engine.store.reusable_profile, _session(session_id))

    @app.post("/api/profile/validate", dependencies=auth)
    async def validate_profile(request: Request):
        # Parse the original JSON bytes, including duplicate-key rejection.
        # No project access, profile persistence, or execution authorization.
        profile = await _body(request, ProjectProfile, 128 * 1024)
        return {"profile": _dump(profile), "digest": profile_digest(profile)}

    @app.post("/api/sessions", dependencies=auth)
    async def start(request: Request):
        body = await _body(request, StartRequest, 256 * 1024)
        if not body.approve_trusted:
            raise HTTPException(409, "Explicit local approval required")
        if not body.task.strip():
            raise HTTPException(422, "Task is required")
        state = await _call(engine.start, body.profile, confirmed=True, task_text=body.task)
        return _dump(state)

    @app.post("/api/sessions/{session_id}/context/suggest", dependencies=auth)
    async def context_suggestions(session_id: str, request: Request):
        await _body(request, Contract, 1024)
        return await _call(suggest_context, engine, _session(session_id))

    @app.post("/api/sessions/{session_id}/prompt", dependencies=auth)
    async def prompt(session_id: str, request: Request):
        body = await _body(request, ManualPromptRequest, 32 * 1024)
        state, text = await _call(prepare_prompt_snapshot, engine, _session(session_id),
                                  body.include, bundle=body.bundle, diagnostic_note=body.diagnostic_note,
                                  compact=body.compact)
        return {"prompt": text, "revision": state.revision,
                "profile_digest": state.profile_digest}

    @app.post("/api/sessions/{session_id}/response/preview", dependencies=auth)
    async def response_preview(session_id: str, request: Request, bundle: bool = False):
        session_id = _session(session_id)
        raw = await _raw_json(request, MAX_BUNDLE_BYTES if bundle else MAX_ENVELOPE_BYTES)

        def preview():
            state = engine.store.get(session_id)
            profile = engine.store.get_profile(session_id)
            patch = None
            if bundle:
                result = StructuredJSONCodec().decode(raw, profile.execution.max_patch_bytes)
                envelope, patch = result.envelope, result.patch
            else:
                envelope = PatchEnvelope.model_validate(decode_json_object(raw))
            _assert_binding(envelope, state)
            for path in envelope.expected_files:
                validate_scope(path, profile.project.allowed_paths, profile.security.protected_paths)
            if patch is not None:
                changes = parse_patch(patch, profile.execution.max_patch_bytes)
                if {change.path for change in changes} != set(envelope.expected_files):
                    raise ValueError("Declared paths do not match patch")
            if engine.store.get(session_id).revision != state.revision:
                raise StateConflict("Session changed during preview")
            return {"envelope": _dump(envelope), "patch": None if patch is None else patch.decode("utf-8"),
                    "revision": state.revision, "profile_digest": profile_digest(profile)}

        # No artifact receipt, Git mutation, verification execution or provider call.
        return await _call(preview)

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
                patch = await run_in_threadpool(base64.b64decode, body.patch_base64, validate=True)
            except (ValueError, binascii.Error):
                raise HTTPException(422, "Invalid patch encoding") from None
            if len(patch) > limit:
                raise HTTPException(413, "Patch too large")
        if (body.envelope.artifact_type == "none") != (patch is None):
            raise HTTPException(422, "Artifact payload mismatch")
        approval = await _call(engine.approve, session_id, confirmed=True)
        state, report = await _call(engine.submit, session_id, body.envelope, patch, approval,
                                    expected_revision=body.expected_revision)
        return {"state": _dump(state), "feedback": json.loads(provider_feedback(report))}

    @app.post("/api/sessions/{session_id}/control/{action}", dependencies=auth)
    async def control(session_id: str, action: str, request: Request):
        session_id = _session(session_id)
        if action == "release":
            body = await _body(request, ReleaseRequest, 1024)
            if not body.confirm:
                raise HTTPException(409, "Explicit release confirmation required")
            branch = await _call(engine.release, session_id, confirmed=True)
            return {"released": True, "retained_branch": branch}
        if action == "reconcile":
            body = await _body(request, ReconcileRequest, 1024)
            if not body.confirm:
                raise HTTPException(409, "Explicit recovery confirmation required")
            return _dump(await _call(engine.reconcile, session_id, confirmed=True,
                                     expected_revision=body.expected_revision))
        operations = {"pause": engine.pause, "resume": engine.resume, "cancel": engine.cancel_waiting}
        if action not in operations:
            raise HTTPException(404, "Unknown action")
        # Controls require an empty JSON object; reject extra fields.
        await _body(request, Contract, 1024)
        return _dump(await _call(operations[action], session_id))

    return app


def serve(engine, port: int = 8765, *, codex_transport=None, provider_tested=False):
    import uvicorn
    app = create_app(engine, port=port, codex_transport=codex_transport,
                     provider_tested=provider_tested)
    print("Private local dashboard URL (do not share): " + app.state.launch_url, flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, proxy_headers=False,
                access_log=False, workers=1, log_level="warning")
