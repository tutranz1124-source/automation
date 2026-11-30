# P2-B patch engine

Library-only primitives for strict UTF-8 LF Git unified diffs, add/modify/delete of regular files, approved path scope, protected filenames, durable SQLite payload receipts, digest deduplication, staged application, candidate tree inspection, rollback and checkpoint acceptance.

The receipt table can use a dedicated database inside private runtime; initialize explicitly. The caller provides the locally persisted operation state and approved profile; P4 must enforce that these are loaded from the authoritative state store, not supplied by a provider. Receipt transitions are separately transactional; crash reconciliation between state, receipts and Git remains P4 work. There is no automatic retry of applying/accepting/rolling_back receipts.

MVP rejects quoted/non-ASCII/space-containing paths, CRLF patch transport, renames, copies, binaries, mode-only changes, executable creation/deletion, protected config/script paths and unsupported patch metadata. Existing executable regular-file modifications may be accepted only if scope permits and mode stays unchanged. This is a conservative subset, not a complete Git patch implementation. Scope and protected lists do not prove arbitrary source code is safe to execute.

Apply validates base HEAD, declared versus parsed paths, clean worktree and git apply --check; then stages via --index. Actual staged paths, modes and tree are checked. Rollback restores only the validated staged paths when the candidate is still exact; unexpected changes or ambiguous partial failures retain evidence and require recovery. Checkpoint acceptance requires the exact independently verified tree; the API does not itself prove verification happened. No CLI exposure, execution runner, automatic push or merge. Windows and real crash behavior remain release gates.

Next P3: approved verification runner, bounded logs, process cleanup, explicit isolation capability and verification report. P4: authoritative session/receipt orchestration and recovery.
