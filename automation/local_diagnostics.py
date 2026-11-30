"""Local-only verification diagnostics; log text is untrusted and never auto-shared."""
import re
from .contracts import VerificationCheck
from .store import StateConflict

# Recognize error families, not arbitrary messages or secret-bearing values.
_PATTERNS = (
    ("assertion", rb"\bAssertionError\b|assertion failed"),
    ("missing_dependency", rb"\bModuleNotFoundError\b|cannot find module|no module named"),
    ("syntax", rb"\bSyntaxError\b|unexpected token|parse error"),
    ("type_error", rb"\bTypeError\b|type error"),
    ("permission", rb"\bPermissionError\b|access is denied|permission denied"),
    ("missing_file", rb"\bFileNotFoundError\b|no such file or directory|\bENOENT\b"),
)
_EXCERPT_BYTES = 2048


def classify_log(payload, status):
    if status in {"timeout", "cancelled", "blocked"}:
        return [status]
    if status == "pass":
        return []
    labels = [label for label, pattern in _PATTERNS if re.search(pattern, payload, re.I)]
    return labels or ["nonzero_exit"]


def local_diagnostics(engine, session_id, iteration):
    with engine._exclusive(session_id):
        state = engine.store.get(session_id)
        if not 1 <= iteration <= state.iteration:
            raise ValueError("Invalid diagnostics iteration")
        report = engine.store.get_report(session_id, iteration)
        if report.task_id != state.task_id:
            raise StateConflict("Report task mismatch")
        if report.apply_status == "fail":
            return {"iteration": iteration, "revision": state.revision, "checks": [],
                    "categories": ["patch_rejected"], "note": "Patch was rejected before verification."}
        evidence = engine.store.iteration_evidence(session_id, iteration)
        if (evidence.get("session_id") != session_id or evidence.get("iteration") != iteration
                or evidence.get("profile_digest") != state.profile_digest
                or evidence.get("status") != report.verification_status
                or [VerificationCheck.model_validate(c) for c in evidence["checks"]] != report.checks):
            raise StateConflict("Verification evidence mismatch")
        checks = []
        for index, check in enumerate(report.checks, 1):
            if check.status == "pass":
                continue
            try:
                raw = engine.verifier.logs.read(session_id, iteration, evidence["operation_id"], check.name)
            except KeyError:
                checks.append({"index": index, "categories": [check.status], "excerpt": "",
                               "log_available": False})
                continue
            # Only a bounded tail, never include it in automatic provider context.
            checks.append({"index": index, "categories": classify_log(raw, check.status),
                           "excerpt": raw[-_EXCERPT_BYTES:].decode("utf-8", errors="replace"),
                           "log_available": True, "excerpt_truncated": len(raw) > _EXCERPT_BYTES})
        return {"iteration": iteration, "revision": state.revision, "checks": checks,
                "categories": sorted({label for check in checks for label in check["categories"]}),
                "note": "Local log excerpts may contain secrets. Categories are heuristic, not proven causes."}
