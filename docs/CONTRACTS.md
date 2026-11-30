# Version 1 contracts (normative design, not implemented)

All external payloads are untrusted. Use strict typed models, reject unknown fields and unsupported schema versions, bound sizes, and validate state-dependent invariants in the engine. IDs are generated locally; timestamps are UTC. Git object IDs are full IDs validated against the actual repository format. Secrets must never appear in outbound payloads.

## ProjectProfile
See config/example.yaml. Locally approved root, file scope, verification argv, time and failure limits, execution policy, and provider type. Resolve paths locally; an AI response cannot modify the profile. Require at least one required verification command and a committed Git baseline. Freeze the approved profile per session; changes require explicit reapproval.

## ProviderResponse / PatchEnvelope
JSON object with schema_version=1, session_id, task_id, iteration (positive integer), base_commit, decision (CONTINUE or DONE), summary, artifact_type (unified_diff or none), artifact_reference (relative basename or null), expected_files (unique relative paths). The adapter normalizes provider output into this envelope; engine computes the actual digest and changed paths. For artifact_type=none, artifact_reference=null and expected_files=[]; no-op CONTINUE is invalid. DONE without a patch requires a fresh verification pass at the accepted HEAD. Never interpret arbitrary prose as a command.
Store artifact bytes in session-owned storage outside target worktree, no implicit URLs or path dereferences. Bind digest, session, iteration and base to an ingestion record. Repeated delivery of the same record is idempotent; a previously consumed digest in another iteration is rejected. Changed bytes for the same iteration require a new attempt only through an explicit local retry policy.

## RunState
schema_version, session_id, task_id, project_id, state, iteration, consecutive_failures, original_commit, last_accepted_commit, candidate_commit (nullable), worktree_id, profile_digest, pending_operation_id (nullable), revision, updated_at, stop_reason (nullable). Store transitions with expected revision in SQLite; event records include prior/new state, operation ID and outcome. SQLite is authoritative for intent, not proof that external Git/process effects occurred.

## VerificationReport
schema_version, session_id, task_id, iteration, base_commit, candidate_digest, resulting_commit (nullable), apply_status (not_run/pass/fail), verification_status (not_run/pass/fail/blocked), rollback_status (not_needed/pass/fail), changed_files, checks[], next_action (request_next/request_fix/review_complete/stop), error_summary.
Each check records local command identifier, status (pass/fail/timeout/cancelled/blocked), exit_code (nullable), duration_ms, bounded redacted excerpt. Full logs local only. Never claim pass for skipped/blocked checks or for baseline failures.

## State machine
INITIALIZED -> COLLECTING_CONTEXT -> WAITING_FOR_PROVIDER -> VALIDATING_PATCH -> CHECKPOINT_CREATED -> APPLYING -> VERIFYING -> ACCEPTING -> REPORTING.
For a no-patch DONE, VALIDATING_PATCH -> VERIFYING without mutation; ACCEPTING confirms the existing checkpoint. Rejected patches -> REPORTING with no mutation. Failed application or verification -> ROLLING_BACK -> REPORTING only after verified restoration. REPORTING -> WAITING_FOR_PROVIDER (next iteration), COMPLETED, or FAILED. On ambiguous or failed rollback -> RECOVERY_REQUIRED; no more automated work.
PAUSED only at safe boundaries. Active cancellation requests terminate owned processes and verify recovery before CANCELLED. Unexpected termination enters RECOVERING on restart. AWAITING_APPROVAL blocks execution until a local decision. Persist operation intent before external mutation and reconcile actual HEAD, dirty state and owned processes after restart; never blindly rerun a pending apply or command.

## Completion gate
DONE + all required checks passed against exact accepted source + no unexplained worktree changes + no pending operations + verified checkpoint. This is technical completion, not proof that every user requirement is met. Final integration is a separate user review.
Iteration attempts (including rejected responses) are bounded; delivery retries do not increment twice. Consecutive failed attempts reset only after a verified accepted iteration. System errors, provider waits and execution time have independent bounded policies. Rollback failure always stops.
