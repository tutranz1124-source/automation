# Local AI Workflow Orchestrator

Windows-first, local-first tool for applying AI-generated patches to isolated Git workspaces, verifying them, and returning concise feedback.

**Status: experimental release candidate. Windows and Ubuntu regression and Chromium manual-workflow acceptance passed; actual local-machine installation and live-provider permissions remain separate release gates.**

## Local setup (Windows)

Python 3.11+ and Git are required. From the repository root:

```bat
start.bat install
start.bat doctor --probe-runner
start.bat demo
start.bat
```

Run `start.bat version` to identify the exact local source commit, checkout cleanliness, package version and whether the imported module resolves to this checkout. This is an installation-identity check, not a dependency audit. `start.bat install` now checks the same identity after dependency and Doctor checks.

### Updating an existing installation

Pause waiting sessions and finish any active operations or provider batches. Close the local dashboard server and all other orchestrator processes before changing source or dependencies. From a clean trusted checkout, record the current commit with `start.bat version`. Run `start.bat update-check --confirm-stopped` before pulling, and review the result. This offline metadata preflight refuses SQLite sidecars, mismatched schema versions, active/recovery sessions, unresolved provider attempts and incomplete releases/receipts. It does not initialize or migrate databases, verify backups or prove processes have stopped; the confirmation is your responsibility. Historical unconfirmed cleanup requires local inspection. Do not remove sidecars or edit records to bypass a blocker. Once reviewed, then run:

```bat
git pull --ff-only origin main
start.bat install
start.bat version
start.bat doctor --probe-runner
```

Stop if any command fails. Repeat `start.bat update-check --confirm-stopped` after updating the installation but before starting the dashboard. A schema mismatch needs a separate reviewed migration procedure; do not use normal startup to bypass it. Do not force reset, delete runtime data, or automatically downgrade a database. Source rollback and runtime recovery are separate operations; back up important runtime and retained Git branches before updating. No automatic pull, dependency upgrade, schema downgrade or destructive environment repair is performed by the launcher. The Windows launcher CI separately exercises installation and offline commands from a parent folder with a space-containing checkout path.

Alternatively create a virtual environment and install with `python -m pip install -c requirements-constraints.txt -e ".[dev]"`. Use `python -m automation --help`.

Runtime defaults to local application data (or XDG data directory on Unix). Override with `--runtime PATH` before the subcommand; use a dedicated private directory outside all target repositories.

### Repairing a broken local Python environment

Close the dashboard, stop all orchestrator/provider/runner processes, and stop any other Python process using this checkout's environment. Keep runtime and project backups separate. If the old Python still works, first run the update-readiness check. If the old Python cannot run, inspect the stopped runtime independently before resuming it.

```bat
start.bat preserve-env --confirm-stopped
start.bat install
start.bat version
start.bat update-check --confirm-stopped
start.bat doctor --probe-runner
```

The preserve command uses the system Python launcher rather than the damaged environment. It renames only the checkout's local `.venv` to a unique ignored `.venv-recovery-...` directory; it does not delete or execute its contents. A missing marker, redirected path or occupied destination is refused. Do not put runtime or project data inside a virtual environment. The preserved environment is not portable and should not be executed under its recovery name. If reinstallation fails, keep both directories and inspect the error; no automatic deletion or restoration occurs. To restore a previously working environment, stop all processes, preserve any new environment separately, then manually move the original directory back to its exact original path. This does not roll back source, schema or runtime changes. Never use an old application version against a newer database without compatibility review.

### Dependency baseline

`requirements-constraints.txt` records the package versions observed in the successful Windows/Ubuntu regression, Chromium and launcher jobs. Explicit `start.bat install` and all three CI paths use these constraints; ordinary startup never invokes pip. Optional browser packages are constrained but not installed by the launcher. Existing environments may be brought back to the tested versions by an explicit install; finish active work first. Package metadata in `pyproject.toml` retains its supported ranges. This is a version baseline, not a hash-locked or offline wheel supply chain; Python 3.11 and 3.13 on Windows and Ubuntu are the tested matrix, not every Python version or platform. Build tools and any additional platform-specific dependencies are not fully locked. Keep this file under review for dependency security and refresh it deliberately with all CI gates, rather than indefinitely freezing versions or automatically upgrading them.

### Source distribution and command reference

A Git checkout is the recommended installation because it preserves the exact commit identity and permits fast-forward updates. The Windows launcher workflow also builds a tracked-source ZIP with a JSON manifest (actual archived commit and SHA-256), extracts it into a new directory, and exercises installation, version reporting, the runner and offline demo before retaining the CI artifact. The archive contains source, not an installed environment, runtime backup or signed release. It does not include Git history; use a new verified snapshot or a normal Git clone for future updates. The archive's manifest is an integrity reference, not an independent signature. Do not run `git pull` or the Git-based release gate in an extracted source archive.

| Task | Command |
| --- | --- |
| Install or explicitly refresh dependencies | `start.bat install` |
| Start the local dashboard | `start.bat` |
| Identify installation | `start.bat version` |
| Inspect stopped runtime | `start.bat update-check --confirm-stopped` |
| Check disposable runner | `start.bat doctor --probe-runner` |
| Preserve a damaged environment | `start.bat preserve-env --confirm-stopped` |
| Run offline workflow fixture | `start.bat demo` |
| Run source-checkout release checks | `start.bat check` |

No installer, application update daemon, public release tag or automatic runtime migration approval is added. Source snapshots are temporary CI artifacts, not a stable release declaration.

### Backup inventory (offline)

Run `start.bat backup-plan --confirm-stopped` only after stopping all runtime and target repository writers. It checks the database scope and verifies each paused or terminal session against its retained Git checkpoint. The local report contains repository paths and commit identities; keep it private. It creates no backup and does not prove restoration or process shutdown.

To capture the verified scope, use a new private destination outside the runtime and every target repository, with an existing parent directory:

```bat
start.bat backup-create "D:\PrivateBackups\workbench-001" --confirm-stopped
```

The command copies stopped databases, creates one self-contained Git bundle per checkpoint, verifies each bundle in an empty disposable bare repository and records SHA-256 and sizes in a final manifest. It will not overwrite an existing destination; partial output is retained without a completed manifest on failure. Keep backups private: database contents and full reachable checkpoint history are not encrypted by the application. Keep repository writers stopped throughout. No automatic restore, live session relocation, remote upload, disk quota or retention policy is introduced.

Independently verify a trusted local backup with `start.bat backup-verify "D:\PrivateBackups\workbench-001"`. Recover evidence and Git history into a separate new directory with `start.bat backup-recover "D:\PrivateBackups\workbench-001" "D:\Recovery\workbench-001" --confirm`. Verification checks the exact package layout, manifest hashes, database schema and session bindings, and unpacks bundles into empty bare repositories. Recovery creates `evidence/` (database copies) and `repositories/` (bare Git repositories retaining the accepted branches). Never launch the application with a backup, recovery directory or its evidence folder as the runtime. Reserved manifest and recovery markers cause normal runtime initialization to refuse these locations, including partial captures. Do not remove markers or copy recovered state into another runtime to bypass this protection. Existing absolute repository/worktree bindings are not rewritten; live session resume and relocation are unsupported. Only same-platform, same-application-version packages are supported by this initial recovery implementation. Treat the packages as private trusted local data, not untrusted downloads or signed archives. See [P13 backup design](docs/P13_BACKUP.md).

### Storage retention review

Use `start.bat storage` for a general bounded runtime inventory, or `start.bat maintenance-plan --confirm-stopped` for an offline retention review after stopping all runtime and repository writers. The latter reuses backup-scope validation and lists paused workspaces to retain, verified terminal worktrees to review for release, and already released sessions. Worktree sizes are bounded logical-byte estimates, not guaranteed reclaimed disk space. Incomplete measurements are flagged, never treated as exact totals. Back up and independently verify before releasing, then use the existing session maintenance control or `start.bat release SESSION_ID --confirm`. A plan is not execution authorization, and it does not verify a backup. Session history, Git branches, databases, logs, artifacts, scratch, inbox and external backups are retained; no automatic deletion or archive relocation is performed.

### Execution trust boundary

Trusted-project verification runs with your operating-system account permissions. A worktree and a process cleanup mechanism are not a sandbox. Local approvals bind the frozen profile, session, exact configured executable resolution, arguments and executable SHA-256. The verifier rechecks those bindings before every command. Executable paths and resolved targets inside the target repository, any managed worktree or verification scratch are refused. An external virtual environment is supported; executable identity does not attest its dependencies, libraries, script contents, child commands or network behavior. Changes to executable resolution or bytes require explicit fresh approval. The entire runtime must be outside every managed target repository and vice versa. Verification refuses executable paths inside runtime storage and preserves replaced scratch directories for local recovery. Existing overlapping installations need manual review, not automatic relocation. Outbound manual and structured prompts also reject recognizable credential paths and literal secret signatures in task text, selected source, path metadata and diagnostic notes. The guard refuses the request instead of silently redacting source; it is heuristic and can miss sensitive content. Review all context before disclosure. The local API additionally rejects conflicting request framing and cross-origin browser metadata; Codex batches revalidate session authorization and provider paths after compatibility preflight, before sending source. Keep the dedicated Codex home outside runtime and target repositories. See [P14 security boundaries](docs/P14_SECURITY.md).

## Local dashboard

Run `start.bat` (or `start.bat serve`) after installing updated dependencies, then open the private URL printed in the terminal. `start.bat --help` lists CLI commands. It listens only on `127.0.0.1:8765` by default; do not share the launch token. The dashboard supports session selection, profile review, task creation, prompt preview, patch review/import, feedback and session controls. Select either the separate envelope/patch format or a single JSON bundle before generating the manual prompt. Review the response and explicitly approve before applying. Pause a waiting session before leaving the machine; closing the browser does not pause its provider deadline. Review the execution policy before starting. See [P5-B UI](docs/P5B_UI.md).

### Keyboard and interaction polish

Use the Skip to workspace link to bypass the session sidebar. Session refreshes preserve scroll position and focus when the focused session is still available. The patch pager moves focus to the preview at page boundaries. Stop controls remain disabled while their current batch's stop request is pending. These are local UI safeguards, not new execution permissions.

### Dashboard layout

The workbench shows the next action for the selected session, hides inactive workflow forms, keeps optional source and prompt settings in disclosure panels, and summarizes feedback before exposing raw JSON. All execution approvals and recovery controls remain explicit. Runtime storage is an on-demand utility below the session workspace. Switching away from unsaved task settings requires confirmation; feedback is bound to the selected report iteration. Lightweight JavaScript interaction checks run in CI without a browser dependency.

### New task form

The task form groups project, task, settings review and execution approval. A readiness hint identifies the first missing requirement, and all configured verification commands can be reviewed without editing advanced JSON. Loading recent settings into an untouched project form needs no redundant replacement confirmation; edited settings still require confirmation. The execution policy remains blocked on recent-project reuse, and the existing complete-profile confirmation remains before starting.

### Reuse recent project settings

In New task, select Recent projects and Use settings. This lists the latest profile per exact stored repository root from the last 100 sessions (up to 20 projects). Loading settings preserves your new task text, resets execution to blocked and requires fresh review/approval. No separate mutable catalog, historical session mutation or automatic execution is introduced.

### Rendering and preview limits

Unchanged session revisions are not repainted during polling. Background tabs poll at a slower interval (15 seconds); foreground active sessions retain the 2-second interval and visibility changes request a refresh. Hidden task settings are not repeatedly validated or serialized for display. Large response previews are divided into pages of at most 65,536 UTF-16 code units, favoring line boundaries and preserving all content. Review every relevant page before approval. The original patch bytes and apply-time gates are unchanged.

### Review context and patches

Suggested paths have individual selection controls and a source-byte budget. The selection is not added to the prompt until Use selected suggestions is clicked; existing paths require replacement confirmation. Patch preview shows the response's declared files, decision, summary and size alongside the complete expandable diff. The full diff opens on review, and apply authorization is disabled until a response is loaded. Preview does not replace authoritative apply-time validation and verification.

### Suggest source context

Use Suggest files in a waiting session to rank committed file metadata by task words and previous changed paths. Suggestions are limited to 16 files and 64 KiB of source bytes and respect allowed/protected paths. Use suggested files explicitly to replace the source selection, then generate and review the prompt. This is a filename heuristic, not semantic analysis; binary/text validity is checked at prompt generation. No provider call is made.

### Local failure diagnostics

Inspect a completed iteration in Local failure diagnostics to view bounded private log excerpts and heuristic error categories. Evidence must match the saved report and profile. Excerpts are never automatically added to prompts or feedback. Write a short, reviewed, non-confidential diagnostic note for manual or Codex mode when useful. Notes reset on session revision changes. Baseline-only failures are not yet supported by this viewer.

### Export accepted changes

For a terminal session, use Accepted changes → Review export → Download patch. The export is the net textual diff between the original commit and the last accepted checkpoint (up to 16 MiB), not the last proposed patch. Failed/cancelled sessions may still contain earlier accepted changes. The retained branch must match the stored accepted commit; export also works after successful release. Unsupported net diffs are rejected rather than partially exported. Review the patch locally, verify the destination is clean and at the original commit, then run `git apply --check` with the downloaded patch before manually applying. No automatic origin mutation or merge is performed.

### Prompt size and compact format

The manual Dashboard defaults to Compact prompt. It removes JSON formatting whitespace and repeated previous-feedback metadata, and keeps Unicode text directly readable. All task content, selected source, response binding and verification results remain intact. Uncheck it for the expanded legacy representation. Both Manual and Codex previews show exact UTF-8 byte counts; these are not token counts. No tokenizer or external service is required. Independent provider calls still receive complete selected context.

### IDE folder handoff

Expand Open in local IDE on a waiting, paused or terminal session and select Find workspace. Copy the verified managed folder path into your editor's Open Folder dialog for read-only review. Avoid editor extensions or background tasks that modify managed files. Copy original folder is available separately for manual patch review/apply. After release, the managed folder is unavailable and only the original folder is offered. Ownership, checkpoint and release evidence are rechecked before copying. Both IDE location and patch handoff share the same read-only checkpoint validation; a reappearing released folder or Git metadata blocks review. No editor process, command, custom URI or shell is launched by the server.

### Local runtime storage

Open Local runtime storage and select Scan storage, or run `start.bat storage`. The inventory reports logical bytes by category, volume free space, and whether the bounded scan was partial (20,000 entries maximum). It skips redirected paths, hard-linked files and inaccessible entries; live files may change while scanning. No files, Git metadata or database records are removed. Use existing explicit Release worktree on a clean terminal session; do not delete scratch or recovery evidence blindly.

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

## Structured provider exchange

The manual two-file workflow is unchanged. For supported structured-output clients, use a single JSON response containing the envelope and patch text (or null for no-patch DONE).

```bat
start.bat provider-schema
start.bat provider-prompt SESSION_ID --include src/example.py
start.bat provider-submit SESSION_ID C:\Private\response.json --approve-trusted
```

Review the generated prompt and provider response before use. These commands never launch a provider or upload data. See [P6-A provider contracts and feasibility](docs/P6A_PROVIDERS.md) for the official Codex CLI integration direction and its limits.

## Experimental Codex batch

Use only a disposable project until all release gates pass. Install the official Codex CLI and sign in with ChatGPT using a separate private CODEX_HOME, following the official CLI documentation. Select a native executable rather than an npm .cmd wrapper. Do not reuse a normal Codex home: enforcing the login method may affect existing authentication. Preview the context with provider-prompt. Then, if you authorize external disclosure of the selected context and trusted local execution:

```bat
start.bat codex-run SESSION_ID --executable "C:\Tools\codex.exe" --codex-home "C:\Private\codex-automation" --include src/example.py --max-calls 1 --approve-provider --approve-trusted --confirm-provider-tested
```

The paths are examples. Each call uses the existing session's iteration and failure limits. No API-key fallback, automatic retry, push or merge. If the installed CLI does not support the restricted permission configuration, use the manual bridge rather than weakening permissions. See [P6-B integration and limitations](docs/P6B_CODEX.md).

## Design

- [Architecture](docs/ARCHITECTURE.md)
- [Contracts](docs/CONTRACTS.md)
- [Security](docs/SECURITY.md)
- [Example profile](config/example.yaml)

Git worktrees and Job Objects are not security sandboxes. No auto-push or merge. Never commit real profiles, task text, patches, logs, credentials or runtime data to this public repository.

Provider attempts: `start.bat provider-attempts SESSION_ID`. If an attempt remains started/uncertain, inspect processes locally; only after confirming they and descendants stopped use `start.bat provider-ack SESSION_ID ITERATION --confirm-stopped`. This does not allow an automatic retry. Live provider launch requires attestation of installed-version permission tests; help/login preflight alone is not a sandbox test. See docs/P7C1_PROVIDER.md.

### Experimental dashboard automation

Manual mode is still the default. Only after installed-version permission tests on disposable projects, launch the dashboard with explicit local paths and attestation:

```bat
start.bat serve --codex-executable "C:\Tools\codex.exe" --codex-home "C:\Private\codex-automation" --confirm-provider-tested
```

Review the exact first prompt and authorize both sharing and trusted execution. Select 1–10 calls. Stop Batch requests cooperative cancellation; inspect durable attempt and session state after interruption. An accepted atomic operation may finish. See [P7-C2](docs/P7C2_DASHBOARD.md).

### Local environment diagnostics

Run `start.bat doctor` to check installed dependencies, Git and runner availability without accessing a target project or Codex. Run `start.bat doctor --probe-runner` to execute a disposable Python stdout/process-cleanup probe. If cleanup is unconfirmed, Doctor retains the temporary directory and reports its local path; inspect processes before removing it. A successful probe does not verify sandbox permissions or provider authentication. The launcher no longer creates environments on ordinary commands: run `start.bat install` explicitly. Installation includes `pip check`. See [P7-D runtime notes](docs/P7D_WINDOWS.md).

## Offline acceptance demo

Run `start.bat demo` to exercise the real engine on a new temporary Git repository and runtime, without calling Codex or touching an existing project. Three fixed provider responses exercise success, failing verification/rollback, and verified completion. The demo also checks pause/resume across reopened services, reports, attempts, original repository preservation and idempotent release. Exit code 0 means this fixture passed; it does not certify Windows on another machine, browser behavior, or provider permissions. Failure retains the temporary fixture path and reports the failed stage; `--keep` also retains a successful fixture. See [release gates](docs/P7E_RELEASE.md).

### Codex compatibility check (no inference)

After installing the official native CLI and signing in with ChatGPT in a dedicated CODEX_HOME, run:

```bat
start.bat provider-check --executable "C:\Tools\codex.exe" --codex-home "C:\Private\codex-automation"
```

This checks version, required help flags and reported login mode; it does not send a model prompt, prove the sandbox, or verify account quota. An interrupted probe blocks subsequent automated calls in the same runtime until explicitly acknowledged with `start.bat provider-check-ack --confirm-stopped` after local process inspection. See [P8-C](docs/P8C_COMPATIBILITY.md). Do not enable live automation based only on this check.


### Release verification (offline)

From a clean trusted checkout after installation:

```bat
start.bat check
```

For an exact commit check, use `.venv\Scripts\python.exe scripts\verify_release.py --expected-commit FULL_SHA`.

The wrapper reports the exact commit and pass/fail for dependency, Python syntax, runner, offline demo and pytest checks. It never certifies browser behavior or live provider permissions. Read [the local handoff](docs/P8E_HANDOFF.md) for release gates and targeted fix instructions. No stable release has been approved.

### Optional real-browser acceptance

The separate Browser acceptance workflow installs test-only Playwright and Chromium on Windows and Linux. It uses a fresh disposable Git repository and runtime, real loopback HTTP and a deterministic local response bundle. It checks creation, pause/resume, context selection, prompt clipboard, patch approval, verification, export, release and narrow-screen overflow. It makes no live provider calls. To run locally after installing the project, install Playwright with `python -m pip install -c requirements-constraints.txt "playwright>=1.50,<2"`, then `python -m playwright install chromium` and `python tests/browser_acceptance.py`. This is not a live Codex test or full accessibility audit.
