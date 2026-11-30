# P13 backup design

## Scope and guarantees

The first deliverable is an offline inventory, not a backup or a restore. The operator must stop all orchestrator, provider, runner and repository writers. No live cross-database transaction or process shutdown proof exists. Reuse update preflight and accepted-checkpoint ownership validation; do not instantiate an engine or initialize missing storage during inventory.

The supported recoverable unit will consist of the state database (profiles, sessions, events, reports, evidence, provider and release records), artifact receipt database, execution log database, and Git objects for each session's original and last accepted commit on the retained automation branch. A completed release retains its branch. A paused workspace must match its accepted commit and be clean, including ignored files. Git worktree metadata contains absolute links to the original repository and runtime, so blindly copying the worktree directory is not a portable restore. Original repository identity is path-bound; future restore must explicitly handle that rather than rewrite session IDs silently.

## Proposed backup format

A fresh private destination outside runtime and target repositories. Versioned manifest with schema/application identity, per-file size/hash, per-session revision and original/accepted commit, and verified self-contained Git bundles. No automatic export or upload. Bundles may include sensitive repository history. Database copies and bundles are unencrypted unless protected by the operator's storage. Reject unexpected files, unsafe paths, sidecars, unresolved operations and shallow or incomplete Git history. Recheck fingerprints and refs before publication; no success manifest on partial failure. Exact same-account process exclusion is an operator requirement, not an enforced global lock.

## Restore boundary

First verify content and extract into a separate recovery location; never overwrite a live runtime, existing repository or retained branch. Do not treat metadata readiness or checksum equality as proof of restore. Preserve original evidence; require deliberate compatibility and path-binding review. Until reconstruction of a managed worktree is supported, backup recovery means access to verified databases and Git commits, not resuming arbitrary relocated sessions.

## Deliberate exclusions

Inbox inputs, scratch and interrupted evidence may be valuable; preserve separately for incident recovery, not automatic deletion. Uncommitted/ignored source, unrelated refs, remote changes, credentials, environment files and provider state are outside checkpoint coverage. Full project disaster recovery remains separate. No cloud, auto-retention or automatic cleanup.

## P13.2 implementation

`backup-create DESTINATION --confirm-stopped` requires a new directory and an existing canonical parent. It copies the stopped databases byte-for-byte and validates hashes and SQLite quick checks. Each retained branch is bundled separately and unpacked into a disposable empty bare repository for object and ancestry checks. All source scope, database fingerprints, and captured file hashes are rechecked before the manifest is published. Failed captures retain partial output without a completed manifest; no existing destination is reused. The manifest is an integrity reference, not a signature or power-loss durability guarantee. Bundle size and disk usage depend on reachable history and are not quota-limited. Destination privacy relies on local OS permissions; Windows ACLs are inherited, not independently enforced. Standalone verification and recovery remain P13.3.

## P13.3 implementation

`backup-verify SOURCE` validates exact known filenames, bounded strict manifest JSON, file sizes and hashes, compatible application/schema versions, offline database integrity, session/profile/release bindings, and independent Git bundle unpacking and ancestry. `backup-recover SOURCE DESTINATION --confirm` performs those metadata and bundle checks while copying database evidence and building new bare Git repositories; it does not check out source or start project code. A recovery receipt is published only after rechecking the source package. A new destination must not overlap the package, active runtime, recorded runtime or recorded target repositories. Recovery is deliberately evidence-only: absolute path-bound profiles, locks and worktree metadata are not reconstructed. Never treat recovered evidence as a runnable runtime. The checks assume private trusted offline storage, same-platform path identity and the same application version. No authenticity signature or hostile concurrent-writer isolation is claimed.

## P13.4 implementation

`maintenance-plan --confirm-stopped` reports the bounded storage inventory and a conservative retention plan. The entire backup scope must be verifiable before suggesting releases. Paused sessions retain their worktrees; terminal sessions with clean accepted checkpoints can be reviewed for release; released sessions retain their branch and history. The worktree sizing pass shares a 20,000-entry budget and reports unknown sizes rather than presenting incomplete scans as exact. Logical bytes include worktree metadata and do not predict allocated bytes reclaimed. No new archive state, bulk release, deletion, compaction, or pruning is introduced. Existing release remains the only removal mechanism. Back up and verify first, and review each release individually. The report is private, read-only and advisory.

## P13.5 integrity hardening

Normal runtime initialization refuses reserved completed/pending backup manifests and recovery evidence markers before creating directories or opening databases. New captures write a pending marker before any database copy; recovery writes markers in both the recovery root and evidence folder before copying state. Creation and verification share the manifest byte limit, and verification requires the recorded repository path to match the stored canonical profile. A repeated completed worktree release now revalidates the retained branch and absence of the old worktree rather than trusting the release receipt alone. These safeguards prevent accidental misuse, not deliberate marker removal or malicious same-account modification. No automatic deletion or cleanup of backup data is added; use the existing reviewed worktree release path only.
