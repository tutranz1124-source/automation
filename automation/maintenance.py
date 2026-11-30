"""Advisory offline retention plan. Never delete or release any files here."""
from pathlib import Path
import sqlite3

from .backup_plan import DATABASES, inspect_backup
from .contracts import RunState
from .storage import MAX_ENTRIES, storage_inventory
from .store import TERMINAL
from .update_readiness import MAX_SESSIONS, fingerprint, offline_database


def inspect_maintenance(root: Path, *, confirmed=False):
    report = {
        "plan_ready": False, "storage": None, "sessions": [], "blockers": [],
        "release_candidate_count": 0, "measured_candidate_bytes": 0,
        "candidate_measurements_complete": False, "backup_verified": False,
        "cleanup_performed": False, "process_quiescence_verified": False,
        "retention_policy": {
            "state_and_evidence": "Retain; no database, artifact or log pruning.",
            "paused": "Retain workspace and checkpoint.",
            "terminal": "Back up and independently verify first; explicitly review release.",
            "released": "Retain branch and session history.",
            "scratch_inbox_unknown": "Retain for local review; never automatically delete.",
            "external_backups": "Keep private; not scanned or deleted by this command.",
        },
    }
    if confirmed is not True:
        report["blockers"].append("Stop all runtime and target repository writers before confirming.")
        return report
    try:
        root = root.expanduser().absolute()
        report["storage"] = storage_inventory(root)
        state_path = root / DATABASES[0]
        before = fingerprint(state_path)
        plan = inspect_backup(root, confirmed=True)
        if not plan["plan_ready"]:
            report["blockers"].extend(plan["blockers"])
            return report
        checkpoints = {item["session_id"]: item for item in plan["checkpoints"]}
        rows = []
        budget = MAX_ENTRIES
        measurements_complete = True
        with offline_database(state_path) as db:
            for sid, revision, raw in db.execute(
                    "SELECT session_id,revision,state_json FROM sessions ORDER BY session_id LIMIT ?",
                    (MAX_SESSIONS + 1,)):
                state = RunState.model_validate_json(raw)
                item = checkpoints.get(sid)
                if (len(rows) >= MAX_SESSIONS or item is None
                        or state.session_id != sid or state.revision != revision
                        or item["revision"] != revision
                        or item["accepted_commit"] != state.last_accepted_commit
                        or item["branch"] != "automation/" + state.worktree_id):
                    raise ValueError("Session snapshot changed")
                candidate = state.state in TERMINAL and not item["worktree_released"]
                action = ("already_released" if item["worktree_released"] else
                          "review_release" if candidate else "retain_workspace")
                size = None
                if candidate:
                    if budget > 0:
                        usage = storage_inventory(root / "worktrees" / state.worktree_id,
                                                  max_entries=budget)
                        budget -= usage["entries_inspected"]
                        if usage["complete"]:
                            size = usage["total_bytes"]
                    if size is None:
                        measurements_complete = False
                rows.append({
                    "session_id": sid, "revision": revision, "state": state.state,
                    "branch": item["branch"], "accepted_commit": item["accepted_commit"],
                    "action": action, "workspace_logical_bytes": size,
                })
        if len(rows) != len(checkpoints) or fingerprint(state_path) != before:
            raise ValueError("Session snapshot changed")
        # Do not advertise a candidate when the source scope changed during
        # measurement. This is advisory, not an execution authorization.
        if inspect_backup(root, confirmed=True) != plan or fingerprint(state_path) != before:
            raise ValueError("Checkpoint scope changed during inspection")
        candidates = [row for row in rows if row["action"] == "review_release"]
        report.update(
            plan_ready=True, sessions=rows, release_candidate_count=len(candidates),
            measured_candidate_bytes=sum(row["workspace_logical_bytes"] or 0 for row in candidates),
            candidate_measurements_complete=measurements_complete,
        )
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        report["blockers"].append("Retention scope could not be safely inspected; preserve data and review locally.")
    return report
