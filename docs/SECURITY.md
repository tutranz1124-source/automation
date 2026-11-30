# Security model and release gates

## Trust boundary
Treat provider output, patch files, repository contents, dependencies and test output as untrusted. Local user-approved profile and execution permissions are authoritative. The dashboard binds to loopback only with host/origin and CSRF protection for mutations; do not expose to LAN. No secret or runtime data is sent to the public tool repository.

## Source isolation
Use a unique managed Git worktree and branch, record original HEAD and last accepted checkpoint, and hold an exclusive repository lock. Never reset, stash, clean or switch the user's original worktree. Validate ownership and exact path before rollback or cleanup. Git worktrees share repository metadata and are not security sandboxes.
Canonicalize paths, reject traversal, absolute/UNC/device/drive-relative paths, alternate data streams, reserved Windows names, symlink/junction/reparse escapes, case collisions and protected paths. Check both old and new names and actual resulting diff. Reject binary patches, submodules, symlink creation, mode changes and rename/copy in MVP; fail closed on unsupported formats. Allow new regular files inside approved scope. Reject modifications to executable verification configuration unless separately approved. Disable unsafe Git hooks/filters or reject repositories requiring them; sanitize inherited Git environment and use explicit cwd.

## Execution
A command allowlist controls what is invoked, not what the invoked code does. Patched application code and tests may execute arbitrary instructions. Default to execution blocked until a verified isolation mechanism or explicit local approval for trusted-project execution. Trusted execution is not a sandbox; never claim network denial or filesystem isolation merely from config. If network denial or isolation is required and unavailable, block. Do not silently downgrade. Use shell-free argv with locally resolved executable, minimal environment, time/output limits, disposable test data, and process tree cleanup. Never use production databases or credentials. Stop if cleanup cannot be confirmed. Do not permit provider to modify approval settings or request escalation.

## Recovery and data handling
Keep immutable artifacts and full logs local, bounded and protected by OS permissions. Redaction is best effort: also minimize disclosure and require explicit scope approval before outbound context. Never transmit browser cookies, tokens, environment dumps or secrets. On rollback, verify HEAD and tracked/untracked state within managed worktree; external side effects are not automatically reversible. Treat unverifiable recovery as a blocking error.
No auto-push or auto-merge in MVP. A final reviewed diff is the handoff.

## Release gates
- Reject stale/duplicate/mismatched artifacts and path escapes (including Windows-specific cases).
- Preserve dirty origin and unrelated branches; reject concurrent sessions for same repository.
- Verify failed patch, failed test, interrupted apply, failed rollback and restart behavior.
- Test timeout, cancellation, process cleanup and unavailable isolation capability.
- Ensure a provider cannot select commands or falsely mark DONE.
- Verify public repository contains no real credentials, logs, project data or browser profiles.
