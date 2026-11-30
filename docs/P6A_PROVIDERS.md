# P6-A — provider exchange and integration feasibility

The engine remains provider-neutral. The existing manual JSON + diff transport is unchanged; the new structured JSON transport returns one object with envelope and patch (UTF-8 text or null). It supplies a strict output schema for official structured-output clients. Both transports converge on the existing orchestrator and its authoritative identity, scope, patch and verification checks. A codec cannot grant execution permissions, access credentials, run a provider, choose commands or accept a checkpoint.

CLI commands:
- provider-schema: emit the structured response JSON Schema.
- provider-prompt SESSION --include src/example.py: prepare a local prompt for review, containing only explicitly selected source and metadata.
- provider-submit SESSION response.json --approve-trusted: validate and submit a single reviewed structured bundle, using the frozen local verification profile.

## Supported integration direction

Official Codex CLI has a noninteractive exec workflow, structured output schema and final-message output. It supports signing in with a ChatGPT account. This avoids a mandatory separately purchased API key, not usage limits or applicable charges. A Codex session is not the existing ChatGPT web conversation, and its model/allowance may differ from web Thinking. Do not promise unlimited inference. See:
- https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan
- https://developers.openai.com/cookbook/examples/codex/build_iterative_repair_loops_with_codex
- https://developers.openai.com/blog/codex-as-a-platform

ChatGPT web remains manual: its consumer terms restrict automatic/programmatic output extraction. No scraping, browser cookie reuse, unofficial endpoints or quota bypass. See https://openai.com/policies/terms-of-use/. A separate official Sign in with ChatGPT developer integration exists, but eligibility and preview limits must be evaluated independently; no direct OAuth/token handling is included here.

P6-B should evaluate a native installed Codex CLI adapter using explicit local opt-in, isolated provider working directory, documented flags, reviewed context, no direct access to target worktree, fixed output schema, bounded response/time, no API-key fallback, no automatic retry after quota/auth errors, and process cleanup. A real installed-version smoke test is a release gate. If those guarantees cannot be established, remain manual. P6-A does not launch Codex or perform any inference. Existing profile provider type remains manual_bridge; structured JSON is an alternate exchange format, not a change to a frozen profile.
