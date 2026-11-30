"""One in-process foreground batch. Durable engine guards remain authoritative."""
from dataclasses import dataclass
from threading import Event, Lock
import uuid

from .codex_provider import ProviderStopped, run_batch
from .providers import prepare_request
from .session_lock import SessionBusy


@dataclass
class _Job:
    session_id: str
    job_id: str
    stop: Event
    finished_iterations: int = 0
    max_calls: int = 1


class BatchController:
    def __init__(self, engine, transport=None):
        self.engine = engine
        self.transport = transport
        self._lock = Lock()
        self._job = None

    @property
    def enabled(self):
        return self.transport is not None

    def status(self):
        with self._lock:
            job = self._job
            return {"enabled": self.enabled, "active": None if job is None else {
                "session_id": job.session_id, "job_id": job.job_id,
                "stop_requested": job.stop.is_set(), "max_calls": job.max_calls,
                "finished_iterations": job.finished_iterations,
            }}

    def _require_enabled(self):
        if not self.enabled:
            raise ProviderStopped("Dashboard automation disabled at server launch")

    def preview(self, session_id, include, diagnostic_note):
        self._require_enabled()
        request = prepare_request(self.engine, session_id, include, diagnostic_note)
        return {"prompt": request.prompt, "prompt_digest": request.prompt_digest,
                "revision": request.revision, "profile_digest": request.profile_digest}

    def stop(self, session_id, job_id):
        with self._lock:
            job = self._job
            if job is None or job.job_id != job_id or job.session_id != session_id:
                raise SessionBusy("Batch no longer active or identity changed")
            job.stop.set()
            return {"stop_requested": True, "job_id": job_id}

    def run(self, session_id, *, include, diagnostic_note, max_calls, expected_revision,
            approved_profile_digest, reviewed_prompt_digest, approve_provider, approve_trusted):
        self._require_enabled()
        if approve_provider is not True or approve_trusted is not True or not 1 <= max_calls <= 10:
            raise ValueError("Both approvals and valid call limit required")
        with self._lock:
            if self._job is not None:
                raise SessionBusy("Another dashboard batch is active")
            job = _Job(session_id, uuid.uuid4().hex, Event(), max_calls=max_calls)
            self._job = job
        try:
            state = self.engine.store.get(session_id)
            if (state.state != "WAITING_FOR_PROVIDER" or state.revision != expected_revision
                    or state.profile_digest != approved_profile_digest):
                raise ProviderStopped("Session or profile changed before batch")
            approval = self.engine.approve(session_id, confirmed=True)

            def finished(state, report):
                with self._lock:
                    job.finished_iterations += 1

            state = run_batch(
                self.engine, session_id, self.transport, include=list(include),
                max_calls=max_calls, approved=True, approval=approval,
                cancelled=job.stop.is_set, on_iteration=finished, compatibility_confirmed=True,
                expected_revision=expected_revision, reviewed_prompt_digest=reviewed_prompt_digest,
                diagnostic_note=diagnostic_note)
            return {"state": state.model_dump(mode="json"), "stop_requested": job.stop.is_set(),
                    "finished_iterations": job.finished_iterations}
        finally:
            with self._lock:
                self._job = None
