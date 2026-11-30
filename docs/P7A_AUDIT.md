# P7-A — cross-module stabilization, initial slice

Pinned baseline af3edaa. Static findings fixed: dashboard patch review revision was checked only in JS; API now requires the revision and passes it to the authoritative locked submit. Review snapshots revision before asynchronous file reading; older session fetches no longer replace newer state. Executable approval formerly resolved virtualenv interpreter symlinks before launch, changing Python's environment. Preserve absolute invocation path, check resolved target against origin/worktree, and verify executable hash. This is not protection from concurrent hostile local filesystem mutation.

Tests added for stale revision after pause/resume, API propagation and POSIX virtualenv execution. Direct source clone unavailable in the review environment (DNS). A standalone Python virtualenv reproduction confirmed the invocation-path issue; full suite not yet run. CI is proposed for disposable fixtures only, no real provider, credentials or target project.

Remaining release gates:
- P7-B: inspect Git metadata/config/index integrity, patch and recovery trust boundaries, cross-database recovery, terminal release, process cleanup, runtime path/redirect handling.
- P7-C: installed Codex flags/auth/effective permission verification, stop on uncertain cleanup, reviewed diagnostics, UI provider controls and race tests; never weaken permissions to force a launch.
- P7-D: Windows Job Object and executable resolution, CRLF and dependency compatibility, native Windows regression.
- P7-E: run all tests, disposable 3–5 iteration demo, interrupted operation and original workspace preservation; actual provider smoke test only with explicit local consent and no confidential source.

Do not treat this audit slice as a complete system review or production release. No changes to actual project workspaces.
