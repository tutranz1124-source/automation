# P1 foundation handoff

Implemented: strict Pydantic contracts, bounded duplicate/alias-rejecting YAML profile loader, canonical profile digest, runtime directory layout, SQLite schema v1, transactional session and event persistence, compare-and-swap revision updates, frozen profile snapshot, safe generic CLI errors, Windows launcher and foundation unit tests.

The event snapshots include pending operation and accepted commit data; they are not proof of filesystem effects. StateStore is a persistence layer, not the orchestrator; legal transitions, iteration policy, recovery and repository locks remain unimplemented. Pydantic frozen models do not deep-freeze nested collections; the stored canonical JSON snapshot is authoritative. Profile validation is schema-only, not local approval or sandbox verification. Runtime directory permissions depend on the OS; no Windows ACL enforcement yet. No real project source or credentials should be stored in this public repository.

Next P2: implement dedicated Git command wrapper, repository identity/lock, managed worktree creation, safe path validation, immutable patch ingestion, check/apply and checkpoint restore. Preserve original worktree. Add disposable Git fixture tests, including Windows-specific path cases. No automatic project command execution until P3 policy gates.

Run foundation tests locally using the README commands. Windows launcher and actual Windows behavior require local verification.
