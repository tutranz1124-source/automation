# P7-E — offline acceptance and release gates

Current status: experimental release candidate source; no production release or live provider certification. The demo uses only a fresh temporary Git repository and runtime, never a supplied project or existing runtime. It exercises the real engine, structured bundle decoder and bounded batch with three deterministic patches: accept, reject and rollback, accept DONE. It checks original bytes/HEAD, durable reports and attempt history, pause/resume after reopening the services, retained checkpoint branch and idempotent release. It returns JSON and a nonzero exit code on failure. Success cleans its own temporary fixture unless --keep; failure preserves evidence. No Codex invocation or quota use.

## Local Windows acceptance

From repository root, run these commands in order:

    start.bat install
    start.bat doctor --probe-runner
    start.bat demo
    .venv\Scripts\python.exe -m pytest -q
    start.bat serve

For the dashboard, use a separate disposable Git repository and private runtime. Verify session creation, source selection, prompt copy, review/import of a matching response, stale revision rejection, failed verification rollback, history, pause/resume, and clean release. Never use actual confidential files or a production project during acceptance. Close the test server after inspection.

## Release gates

- Linux and Windows regression matrices: all required checks green for exact release commit.
- Offline acceptance fixture: exit 0 and three expected outcomes on both platforms.
- Windows native runner: stdin/stdout, timeout, child cleanup and cancellation verified.
- Browser: real manual bridge and session controls exercised; stale review and stop behavior verified.
- Recovery: crash injection before/after Git mutations and persistence, original repo preserved.
- Live Codex: only after explicit local consent and a disposable permission test on the installed CLI version; verify account mode, effective target read/write denial, bounded process cleanup and quota behavior. No confidential context, no weaker fallback. Leave automatic provider disabled if this gate is unverified.
- Security: trusted-project execution is not a sandbox; no automatic push, merge, or browser scraping.

The available review environment cannot clone GitHub (DNS failure), and the connector exposes only PR-associated workflow runs. Do not infer successful tests from a committed workflow. Use GitHub Actions or the local commands to collect real evidence. Do not publish a stable release until gates are met.
