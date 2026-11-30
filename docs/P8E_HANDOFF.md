# P8-E — release acceptance handoff

Status: experimental release candidate, NOT a stable release. Feature work is frozen pending runtime evidence. Review baseline 4117745. Container GitHub DNS resolution fails; commit status and PR-associated workflow lookup returned no results. Earlier targeted JSON decoder and context reader reports are not full application runs. The new acceptance wrapper's isolated mocked-subprocess unit tests passed 5/5 on Python 3.13.5. No full regression, browser, Windows or live Codex test has been established in this review.

## Local Windows workflow

Use a clean checkout of this repository, not a target project. Do not reset or overwrite user changes. In CMD at the automation repository:

    git status --short
    git pull --ff-only origin main
    start.bat install
    .venv\Scripts\python.exe scripts\verify_release.py

Optional: redirect stdout to an external report file (outside the repository), and stderr to a separate local log. The script checks ordinary Git status and exact HEAD before and after; optionally pass --expected-commit with the full SHA. It runs pip check, compileall, doctor probe, disposable three-iteration demo and full pytest. Exit zero signifies these offline commands passed only. It does not install packages, invoke Codex, launch browsers or publish anything. A timeout or unavailable command stops subsequent checks; inspect descendants before rerunning. Git status is not a security boundary, and ignored files or hidden index flags can affect a local checkout. Use a fresh trusted clone for acceptance. JavaScript syntax still requires node --check automation/web/bootstrap.js separately; CI already includes this check.

## Codex local handoff

Goal: validate and fix existing behavior only. Read this file, docs/P7E_RELEASE.md and docs/P8C_COMPATIBILITY.md. Record exact commit, Python/Git/Windows versions and the first failed stage. Run the offline gate in the installed venv, preserve the complete local output, and inspect only failing tests and directly affected files. Start with import, dependency, schema, Git path and native runner errors. Apply small fixes and add targeted regression coverage. Re-run affected tests, then the full gate on a clean committed candidate. Do not weaken fail-closed behavior, delete user data, change verification semantics to force a pass, skip failing tests, or auto-push changes. Do not run actual Codex inference or access a real target project during offline verification.

After the offline gate passes, verify the manual Dashboard on a separate disposable project (see P7E). Run provider-check on the installed native CLI only with local consent. Effective permission tests and one explicitly authorized disposable inference remain separate gates; preflight alone is insufficient. Keep automatic provider disabled if those gates fail or remain untested.

## Evidence required before stable release

| Gate | Status at handoff |
| --- | --- |
| Linux and Windows CI matrix | Unconfirmed |
| Full offline acceptance and pytest | Unconfirmed |
| JavaScript syntax and real browser flows | Unconfirmed |
| Windows process containment and cancellation | Unconfirmed |
| Crash recovery integration | Unconfirmed |
| Live Codex permission / authentication / inference | Unconfirmed |
| Release wrapper isolated unit tests | 5 passed |
| Stable release approval | Not granted |

Do not add another feature phase until local execution produces concrete failures or these gates pass. No v1.0 tag or release published.

## Runtime validation follow-up

Baseline f686fa0: reproduced false-clean checkout using real Git assume-unchanged. The release gate now validates top-level identity, strips ambient GIT_* overrides and rejects hidden/conflicted index entries. The 9 release-wrapper tests passed locally (5 mocked, 4 real Git cases, including two flag variants). The wrapper remains intended for trusted fresh clones; it is not a filesystem sandbox or proof against concurrent mutation. The CI diagnostic change allows independent checks to report failures even when another check fails, provided dependencies installed. CI results are still required; a draft PR is used for accessible PR-associated workflow evidence. No stable release or live inference.

## Windows regression follow-up — run 15

Ubuntu 3.11 and 3.13: 180 passed, 8 skipped each. Windows 3.11: 176 passed, 4 failed, 8 skipped; Windows 3.13: 175 passed, 5 failed, 8 skipped. All runner probes passed after unnamed job creation fix. Both demos completed the three iterations and release, then failed temporary-directory deletion with PermissionError. Proposed targeted fixes: retry deletion only for read-only regular single-link files inside the freshly created disposable tree, and wait for zero job accounting, primary process exit signal and pipe EOF jointly within the existing cleanup deadline. Windows process completion is asynchronous; the previous zero-counter short circuit could report false uncertainty. A short bounded normal-exit accounting grace addresses a possible race behind the intermittent batch failure; the precise cause of that batch failure was not exposed in run 15. Added diagnostic metadata and report assertion, without relaxing cleanup checks. These changes require fresh CI evidence; Job Object accounting and stdout EOF are not proof against detached processes or external brokers. No live provider or production data used.
