# Local AI Workflow Orchestrator

Windows-first, local-first tool for applying AI-generated changes to isolated Git workspaces, verifying them, and returning concise feedback.

**Status: Phase 1 foundation. No patch execution, provider automation or dashboard yet.**

## Local setup (Windows)
Python 3.11+ is required. From the repository root:
```bat
start.bat install
start.bat init
start.bat validate-profile config\example.yaml
.venv\Scripts\python.exe -m pytest
```
Alternatively create a virtual environment, install with `python -m pip install -e ".[dev]"`, then run `python -m automation init`.

Runtime defaults to the current user's local application data (or XDG data directory on Unix). Override with `python -m automation --runtime PATH init`. Use a dedicated private directory outside any target repository. The CLI validates schema only, not actual repository paths, command safety, isolation or execution permissions. It never runs project commands.

## Design
- [Architecture and roadmap](docs/ARCHITECTURE.md)
- [Data contracts and state transitions](docs/CONTRACTS.md)
- [Security and release gates](docs/SECURITY.md)
- [Example project profile](config/example.yaml)
- [P1 handoff](docs/P1_FOUNDATION.md)

The MVP begins with a manual provider bridge. Fully automated operation requires supported provider integration; no separate API purchase is required by the local engine, but provider limits and terms vary. Git worktrees are not execution sandboxes. No auto-push or merge in MVP. Never commit real project profiles, patches, logs, credentials or runtime data to this public repository.
