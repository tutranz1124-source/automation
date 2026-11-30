# Architecture — Phase 0

## Goal
Run bounded iterations: receive a provider response, validate a patch, apply to an isolated workspace, verify, report, and continue or stop. The local engine is provider- and IDE-independent. Never assume access to a browser subscription enables unattended programmatic use. Manual bridge is the initial integration, not the final UX.

## Components and ownership
| Component | Responsibility |
|---|---|
| Provider adapter | Exchange scoped context and responses through a supported interface; never choose local commands |
| Context builder | Explicitly approved file scope, bounded incremental diffs, redacted summaries |
| Ingestion | Immutable artifact copy, SHA-256, size limits, schema validation, exact session/iteration/base binding |
| Workspace manager | Unique worktree and branch, exclusive per-repository lock, expected HEAD, clean checkpoints |
| Patch engine | Validate actual paths and change types, check and apply; no arbitrary instructions or script dispatch |
| Verification | Locally approved argv, bounded runtime/output, isolation and process cleanup |
| Orchestrator | Durable state machine, cancellation, limits, recovery and completion gate |
| Store | SQLite transactional state, event history and artifact references |
| Dashboard | Loopback-only controls; no autonomous security or state-transition decisions |

## Execution
1. Create a session from committed source. Reject dirty origin in MVP; do not stash or reset it.
2. Record baseline and establish trusted verification profile. Run baseline checks under the same execution policy or block if unavailable.
3. Exchange a bounded context bundle with provider; wait for explicit response.
4. Validate response and patch; persist intent before mutation.
5. Apply only inside managed worktree; inspect resulting diff.
6. Verify under an approved execution policy; preserve logs and candidate diff on failure, restore last accepted checkpoint.
7. On success, create local checkpoint commit and record it. User review is required before integrating changes into original branch.
8. Report actual outcome. DONE is conditional on completion gate, never provider assertion alone.

## Roadmap
- P0: architecture, contracts, security (this baseline).
- P1: package foundation, strict config, migrations, durable event/checkpoint store.
- P2: workspace and patch validation, rollback, Windows path tests.
- P3: verification runner, process cleanup, explicit isolation capability gates.
- P4: state machine, manual provider, crash recovery, end-to-end CLI.
- P5: local dashboard after recovery tests.
- P6: supported provider integrations, incremental context.
- P7: security and reliability hardening, 3–5 iteration acceptance demonstration.

## Non-goals
No required cloud services, paid API keys, framework-heavy multi-agent runtime, multi-user auth, unattended push/merge, automatic execution of provider-supplied commands, or unsupported browser automation.

## Acceptance
A disposable repository demonstrates successful and failing patches across at least 3–5 iterations, original branch and worktree remain unchanged, duplicate and stale patches are rejected, verified rollback succeeds, process interruption recovers without double-applying, and iteration/time/failure limits terminate cleanly. Manual provider tests are not evidence of fully automated provider operation.
