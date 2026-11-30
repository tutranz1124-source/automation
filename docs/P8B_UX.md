# P8-B — dashboard workflow simplification

Manual mode is default; the Codex tab is enabled only if the server enables the provider. Both use a shared explicit source selection field. Switching workflow clears reviewed prompt and patch approvals. Global Stop remains accessible while viewing another session, independently of the selected workflow. Cancellation is cooperative. Activity, attempt history and maintenance controls are collapsed by default; recovery details open for RECOVERY_REQUIRED. Latest persisted feedback is loaded when a report is expected, with stale request protection. Session search filters known project names (loaded during selection), IDs and state; no project catalog or extra persistence is introduced.

New task resets draft. New task from this profile copies the selected frozen profile, not the task, and resets execution policy to blocked and all approvals. Scope and commands can be expanded and edited. Existing session locks and backend validations remain authoritative; release the existing clean worktree before starting another session on the same repo. No token storage, automatic upload, server permission changes or new provider access.

Static HTML/JS ID cross-reference checks completed; added markup regression test, not yet run with full suite. Browser behavior, accessibility and Windows runtime require local verification. No live provider calls.
