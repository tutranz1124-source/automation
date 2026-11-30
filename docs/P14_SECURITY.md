# P14 security boundaries

## P14.1: execution approval

Trusted local callers create approvals after explicit user consent; providers do not supply execution commands or approval objects. LocalApproval is an in-process data structure, not a cryptographic capability or boundary against hostile Python code. The frozen profile digest and session identity are checked, together with the command name, arguments, required flag, configured executable resolution and SHA-256. The invocation path and resolved target must be outside the origin, managed worktree storage and verification scratch. Preserve external virtualenv interpreter invocation paths.

Previously the verifier compared the caller's executable digest to the caller's supplied executable but did not independently bind argv[0] to that executable. It also checked only the selected worktree, not other managed worktrees. P14.1 closes these inconsistencies and rechecks each command before launch. The platform runner independently hashes the executable before launch. A PATH or executable change blocks the current approval. Reapproval requires an explicit local decision; there is no automatic reapproval in the execution loop.

## Remaining threat model

The OS account remains the trust boundary. Trusted commands can read or modify files and make network requests using the account's permissions. Hashing one executable does not validate loaded DLLs, libraries, dependencies, interpreter scripts, package managers or subprocesses. Same-account concurrent file replacement between checks and launch is not prevented. POSIX process groups cannot detect detached descendants; Windows Job Objects are process containment, not filesystem/network isolation. Unsupported isolated or network-denial policy remains blocked. Do not run untrusted project code. Provider authentication and context disclosure are separate approval boundaries.

## P14.2: local storage and cleanup boundaries

The production composition root and offline backup inspection bind WorkspaceManager to the entire canonical runtime directory, not merely worktree storage. Target repositories cannot contain or be contained by runtime storage. Ownership checks revalidate the storage roots and managed worktree path. Executable checks also exclude the entire configured runtime. Repository locks must be private regular files; session lock acquisition rejects redirected or noncanonical parents. Verification tracks scratch root and per-command directory filesystem identities, rechecking before creation and removal. A replaced directory is preserved and the operation requires recovery rather than blindly deleting it. These are defensive checks for accidental changes and trusted local operations, not race-free directory handles, filesystem sandboxing, or hostile same-account isolation. Existing sessions with overlapping runtime/project paths must be inspected locally; no automatic relocation or deletion occurs.
