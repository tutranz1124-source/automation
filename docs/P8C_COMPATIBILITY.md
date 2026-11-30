# P8-C — local Codex compatibility screening

The official CLI documentation confirms exec --ignore-user-config, --ignore-rules, --ephemeral, --output-schema, --output-last-message and stdin prompt. Explicit windows.sandbox=mxc is documented to fail rather than fall back. windows.require_mxc is an administrator-managed requirements setting, not an ordinary config override, so it is not injected. See https://learn.chatgpt.com/docs/cli/reference and https://learn.chatgpt.com/docs/config-file/config-reference .

provider-check runs only version/help/login-status via the existing bounded native runner. It uses the same executable, dedicated CODEX_HOME and sanitized environment as inference; no raw auth/log output, target project context, model request or API key fallback. The output records executable SHA-256, a path-independent configured-policy SHA-256, parsed version and flag/login checks. The policy digest describes requested options, not actual enforcement. Login status reports stored account mode, not service availability or quota. Unknown output fails closed, including legitimate CLI output formats not recognized by this version. An explicit default .codex directory is rejected. Child PATH excludes relative default entries.

A separate SQLite singleton guard is claimed before the probe. Known stopped probes clear it; unknown outcome or interruption leaves it in place and blocks automated calls in this runtime. The operator can acknowledge only after confirming processes stopped, using provider-check-ack --confirm-stopped. No session iteration is consumed by a standalone probe. Other runtimes are outside this advisory guard.

## Actual permission and inference release gates

1. Run doctor --probe-runner and demo, then provider-check on the installed native CLI. Verify the executable hash, version and policy digest.
2. Use the official sandbox diagnostic commands for the installed platform and named permission profile (https://learn.chatgpt.com/docs/agent-approvals-security and https://learn.chatgpt.com/docs/permissions). On a disposable fixture verify an allowed read succeeds, outside-root read/write and scratch writes are denied, and sandboxed network access is denied. Do not use sensitive data, a production repo or a weaker fallback. CLI sandbox diagnostics alone cannot prove the full inference tool surface.
3. Independently verify the actual exec configuration and effective tool permissions; managed configuration can constrain or alter requested settings. If the installed version cannot establish the intended restriction, leave live automation disabled.
4. Only after those gates, explicitly authorize one disposable Codex call using the existing max-calls=1 and permission attestation. Inspect actual response, cleanup, quota behavior and local verification. Do not treat login success as live inference success.

Container has no installed Codex executable and cannot resolve GitHub. The five new tests are source coverage; no actual Codex login, sandbox test, inference or full regression suite was executed here. No automatic provider enablement.
