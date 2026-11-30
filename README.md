# Local AI Workflow Orchestrator

A Windows-first, local-first tool for applying AI-generated changes to isolated Git workspaces, verifying them, and returning concise feedback for subsequent iterations.

**Status: Phase 0 — design baseline only. No executable engine yet.**

The MVP begins with a manual provider bridge. Fully automated operation requires a supported provider integration; no separate API purchase is required by the local engine, but provider availability, usage limits and terms vary.

## Design
- [Architecture and roadmap](docs/ARCHITECTURE.md)
- [Data contracts and state transitions](docs/CONTRACTS.md)
- [Security and release gates](docs/SECURITY.md)
- [Example project profile](config/example.yaml)

Python, SQLite, Git CLI and a loopback-only local dashboard are planned. Git worktrees isolate source changes, not arbitrary code execution. No auto-push or merge in the MVP. Never commit real project profiles, patches, logs, credentials or runtime data to this public repository.
