# Local AI Workflow Orchestrator

Windows-first, local-first tool for applying AI-generated patches to isolated Git workspaces, verifying them, and returning concise feedback.

**Status: P4-B experimental manual CLI; runtime and Windows integration tests not yet verified. No automatic browser/provider integration or dashboard.**

## Local setup (Windows)

Python 3.11+ and Git are required. From the repository root:

```bat
start.bat install
start.bat init
start.bat validate-profile config\example.yaml
.venv\Scripts\python.exe -m pytest
```

Alternatively create a virtual environment and install with `python -m pip install -e ".[dev]"`. Use `python -m automation --help`.

Runtime defaults to local application data (or XDG data directory on Unix). Override with `--runtime PATH` before the subcommand; use a dedicated private directory outside all target repositories.

## Experimental manual workflow

Start with a disposable clean Git repository. Copy config/example.yaml to a private profile outside the tool repo. Set its real project root, explicit allowed paths and trusted local verification commands. The example remains blocked. Only for code you trust and after reviewing commands, set verification.mode to trusted_project and security.require_network_denial to false. This is not a sandbox. On Windows use a native executable (e.g. python.exe or node.exe), not .cmd/.bat. Avoid commands that write to the worktree. Save the task in a private UTF-8 text file.

```bat
start.bat start C:\Private\project.yaml --task-file C:\Private\task.txt --approve-trusted
start.bat list
start.bat prompt SESSION_ID --include src/example.py
start.bat submit SESSION_ID C:\Private\response.json --patch C:\Private\change.patch --approve-trusted
start.bat feedback SESSION_ID
start.bat status SESSION_ID
```

Replace SESSION_ID and paths with real local values. Review the prompt before manually sharing with a provider. Save the response envelope and patch separately; for no-patch DONE omit --patch. Submit reapproves the frozen local command profile. Repeat only while WAITING_FOR_PROVIDER. No API access is required by the manual engine.

Use inspect and resume to examine a stopped session, pause/resume for a waiting session, and cancel to stop at a waiting boundary. A terminal clean session can be released explicitly with `start.bat release SESSION_ID --confirm`; the checkpoint branch remains. Do not delete locks or reset a worktree during recovery without investigating first. See [P4-B handoff](docs/P4B_CLI.md).

## Design

- [Architecture](docs/ARCHITECTURE.md)
- [Contracts](docs/CONTRACTS.md)
- [Security](docs/SECURITY.md)
- [Example profile](config/example.yaml)

Git worktrees and Job Objects are not security sandboxes. No auto-push or merge. Never commit real profiles, task text, patches, logs, credentials or runtime data to this public repository.
