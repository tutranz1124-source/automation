"""Metadata-only provider feedback. Never automatically share raw logs or paths."""
import json
from .contracts import VerificationReport


def provider_feedback(report: VerificationReport) -> str:
    # Revalidate nested collections; omit free text, changed paths and raw logs.
    report = VerificationReport.model_validate(report.model_dump())
    payload = {
        "schema_version": 1,
        "session_id": report.session_id,
        "task_id": report.task_id,
        "iteration": report.iteration,
        "base_commit": report.base_commit,
        "resulting_commit": report.resulting_commit,
        "apply_status": report.apply_status,
        "verification_status": report.verification_status,
        "rollback_status": report.rollback_status,
        "changed_file_count": len(report.changed_files),
        "checks": [{"index": i + 1, "status": c.status, "exit_code": c.exit_code,
                    "duration_ms": c.duration_ms} for i, c in enumerate(report.checks)],
        "next_action": report.next_action,
        "detail_policy": "Raw logs and paths withheld; local user review required for additional context.",
    }
    return json.dumps(payload, ensure_ascii=True, indent=2)
