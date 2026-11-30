"""Local manual bridge CLI. Never connects to an AI website or uploads files."""
import argparse
import json
import logging
from pathlib import Path
import sqlite3
import sys
import yaml
from pydantic import ValidationError

from .config import load_profile, profile_digest
from .feedback import provider_feedback
from .manual_bridge import load_response, load_task, prepare_prompt
from .runtime import Runtime, default_runtime
from .services import build_engine
from .store import StateStore
from .diagnostics import diagnose_error

LOG = logging.getLogger("automation")


def _json(value):
    print(json.dumps(value, ensure_ascii=True, indent=2))


def _state(state):
    _json(state.model_dump(mode="json"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Local AI Orchestrator — experimental manual bridge")
    parser.add_argument("--runtime", type=Path, default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="Initialize local runtime and database")
    sub.add_parser("storage", help="Inspect existing runtime sizes without modifying files")
    maintenance = sub.add_parser("maintenance-plan", help="Review offline storage and worktree release candidates")
    maintenance.add_argument("--confirm-stopped", action="store_true",
                             help="Confirm all runtime and target repository writers are stopped")
    backup = sub.add_parser("backup-plan", help="Inspect offline backup scope and accepted checkpoints")
    backup.add_argument("--confirm-stopped", action="store_true",
                        help="Confirm all runtime and target repository writers are stopped")
    create_backup = sub.add_parser("backup-create", help="Create a private offline checkpoint backup")
    create_backup.add_argument("destination", type=Path)
    create_backup.add_argument("--confirm-stopped", action="store_true",
                               help="Confirm all runtime and target repository writers are stopped")
    verify_backup = sub.add_parser("backup-verify", help="Verify a trusted local backup package")
    verify_backup.add_argument("source", type=Path)
    restore_backup = sub.add_parser("backup-recover", help="Recover evidence and Git history into a new directory")
    restore_backup.add_argument("source", type=Path)
    restore_backup.add_argument("destination", type=Path)
    restore_backup.add_argument("--confirm", action="store_true", help="Explicitly create a separate recovery directory")
    update = sub.add_parser("update-check", help="Inspect offline runtime metadata before an update")
    update.add_argument("--confirm-stopped", action="store_true",
                        help="Confirm all orchestrator, runner and provider processes are stopped")
    demo = sub.add_parser("demo", help="Run offline disposable three-iteration acceptance fixture")
    demo.add_argument("--keep", action="store_true", help="Retain successful fixture for inspection")
    doctor = sub.add_parser("doctor", help="Check local dependencies and optional disposable runner probe")
    doctor.add_argument("--probe-runner", action="store_true")
    serve = sub.add_parser("serve", help="Launch private loopback dashboard")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--codex-executable", type=Path)
    serve.add_argument("--codex-home", type=Path)
    serve.add_argument("--confirm-provider-tested", action="store_true")
    validate = sub.add_parser("validate-profile", help="Validate profile shape without executing anything")
    validate.add_argument("profile", type=Path)
    start = sub.add_parser("start", help="Create worktree and run baseline for a trusted project")
    start.add_argument("profile", type=Path)
    start.add_argument("--task-file", type=Path, required=True)
    start.add_argument("--approve-trusted", action="store_true",
                       help="Explicitly permit trusted project commands with your OS permissions")
    ls = sub.add_parser("list", help="List recent local sessions")
    ls.add_argument("--limit", type=int, default=100)
    for name in ("status", "inspect", "pause", "resume", "cancel", "release", "reconcile", "prompt", "submit", "feedback"):
        p = sub.add_parser(name)
        p.add_argument("session")
        if name == "release":
            p.add_argument("--confirm", action="store_true", help="Remove verified clean worktree; retain branch")
        if name == "reconcile":
            p.add_argument("--confirm", action="store_true",
                           help="Confirm interrupted processes stopped; reconcile only proven effects")
        if name == "prompt":
            p.add_argument("--include", action="append", default=[], help="Explicit accepted source path to include")
        if name == "submit":
            p.add_argument("envelope", type=Path)
            p.add_argument("--patch", type=Path)
            p.add_argument("--approve-trusted", action="store_true",
                           help="Reapprove frozen local command profile for this invocation")
        if name == "feedback":
            p.add_argument("--iteration", type=int)
    sub.add_parser("provider-schema", help="Print structured provider response schema")
    provider_prompt = sub.add_parser("provider-prompt", help="Prepare structured provider prompt locally")
    provider_prompt.add_argument("session")
    provider_prompt.add_argument("--include", action="append", default=[])
    provider_submit = sub.add_parser("provider-submit", help="Submit a reviewed structured response bundle")
    provider_submit.add_argument("session")
    provider_submit.add_argument("bundle", type=Path)
    provider_submit.add_argument("--approve-trusted", action="store_true")
    codex = sub.add_parser("codex-run", help="Experimental bounded foreground Codex batch")
    codex.add_argument("session")
    codex.add_argument("--executable", type=Path, required=True)
    codex.add_argument("--codex-home", type=Path, required=True)
    codex.add_argument("--include", action="append", default=[])
    codex.add_argument("--max-calls", type=int, default=1)
    codex.add_argument("--approve-provider", action="store_true",
                       help="Authorize sending task and selected source, including later revisions, to Codex")
    codex.add_argument("--approve-trusted", action="store_true")
    codex.add_argument("--confirm-provider-tested", action="store_true",
                       help="Attest installed-version permissions were tested locally on a disposable project")
    check = sub.add_parser("provider-check", help="Check local Codex version, flags and login without inference")
    check.add_argument("--executable", type=Path, required=True)
    check.add_argument("--codex-home", type=Path, required=True)
    check.add_argument("--timeout", type=int, default=45)
    probe_ack = sub.add_parser("provider-check-ack", help="Acknowledge interrupted compatibility probe")
    probe_ack.add_argument("--confirm-stopped", action="store_true")
    attempts = sub.add_parser("provider-attempts", help="List local provider attempt metadata")
    attempts.add_argument("session")
    ack = sub.add_parser("provider-ack", help="Resolve interrupted provider attempt without retrying it")
    ack.add_argument("session")
    ack.add_argument("iteration", type=int)
    ack.add_argument("--confirm-stopped", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        if args.command == "demo":
            if args.runtime is not None:
                raise ValueError("Demo always creates its own disposable runtime")
            from .demo import run_demo
            result = run_demo(keep=args.keep)
            _json(result)
            return 0 if result["passed"] else 1
        if args.command == "doctor":
            from .doctor import diagnose
            result = diagnose(probe_runner=args.probe_runner)
            _json(result)
            return 0 if result["ready"] else 1
        if args.command == "provider-schema":
            from .providers import response_schema
            _json(response_schema())
            return 0
        if args.command == "validate-profile":
            profile = load_profile(args.profile)
            print(json.dumps({"valid": True, "profile_digest": profile_digest(profile),
                              "execution_available": False}))
            return 0
        if args.command == "storage":
            from .storage import storage_inventory
            _json(storage_inventory(args.runtime or default_runtime()))
            return 0
        if args.command in {"backup-verify", "backup-recover"}:
            from .backup_recovery import verify_backup, recover_backup
            if args.command == "backup-verify":
                result = verify_backup(args.source)
                success = result["backup_verified"]
            else:
                result = recover_backup(args.source, args.destination, args.runtime or default_runtime(),
                                        confirmed=args.confirm)
                success = result["recovery_created"]
            _json(result)
            return 0 if success else 1
        if args.command == "backup-create":
            from .backup_package import create_checkpoint_backup
            result = create_checkpoint_backup(args.runtime or default_runtime(), args.destination,
                                              confirmed=args.confirm_stopped)
            _json(result)
            return 0 if result["backup_created"] else 1
        if args.command == "maintenance-plan":
            from .maintenance import inspect_maintenance
            result = inspect_maintenance(args.runtime or default_runtime(), confirmed=args.confirm_stopped)
            _json(result)
            return 0 if result["plan_ready"] else 1
        if args.command == "backup-plan":
            from .backup_plan import inspect_backup
            result = inspect_backup(args.runtime or default_runtime(), confirmed=args.confirm_stopped)
            _json(result)
            return 0 if result["plan_ready"] else 1
        if args.command == "update-check":
            from .update_readiness import inspect_update
            result = inspect_update(args.runtime or default_runtime(), confirmed=args.confirm_stopped)
            _json(result)
            return 0 if result["metadata_ready"] else 1
        runtime = Runtime.initialize(args.runtime or default_runtime())
        store = StateStore(runtime.database)
        store.initialize()
        if args.command == "init":
            print(json.dumps({"initialized": True, "runtime": str(runtime.root),
                              "execution_available": False}))
        elif args.command == "list":
            _json([s.model_dump(mode="json") for s in store.list_sessions(limit=args.limit)])
        elif args.command == "status":
            _state(store.get(args.session))
        elif args.command == "feedback":
            state = store.get(args.session)
            iteration = args.iteration if args.iteration is not None else state.iteration
            print(provider_feedback(store.get_report(args.session, iteration)))
        else:
            engine = build_engine(runtime)
            if args.command == "serve":
                from .dashboard import serve as serve_dashboard
                transport = None
                if args.codex_executable or args.codex_home or args.confirm_provider_tested:
                    if not (args.codex_executable and args.codex_home and args.confirm_provider_tested):
                        raise ValueError("All Codex dashboard launch options are required")
                    from .codex_provider import CodexTransport
                    transport = CodexTransport.create(args.codex_executable, args.codex_home,
                                                      engine.verifier.scratch_root)
                serve_dashboard(engine, args.port, codex_transport=transport,
                                provider_tested=args.confirm_provider_tested)
            elif args.command == "start":
                state = engine.start(load_profile(args.profile), confirmed=args.approve_trusted,
                                     task_text=load_task(args.task_file))
                _state(state)
            elif args.command == "prompt":
                # Local preview only. Review contents before copying to a provider.
                print(prepare_prompt(engine, args.session, args.include))
            elif args.command == "submit":
                reviewed_state = store.get(args.session)
                profile = store.get_profile(args.session)
                envelope, patch = load_response(args.envelope, args.patch, profile.execution.max_patch_bytes)
                approval = engine.approve(args.session, confirmed=args.approve_trusted)
                state, report = engine.submit(args.session, envelope, patch, approval,
                                              expected_revision=reviewed_state.revision)
                _json({"state": state.model_dump(mode="json"),
                       "feedback": json.loads(provider_feedback(report))})
            elif args.command == "provider-prompt":
                from .providers import prepare_request
                print(prepare_request(engine, args.session, args.include).prompt)
            elif args.command == "provider-submit":
                from .providers import load_bundle
                reviewed_state = store.get(args.session)
                result = load_bundle(engine, args.session, args.bundle)
                approval = engine.approve(args.session, confirmed=args.approve_trusted)
                state, report = engine.submit(args.session, result.envelope, result.patch, approval,
                                              expected_revision=reviewed_state.revision)
                _json({"state": state.model_dump(mode="json"),
                       "feedback": json.loads(provider_feedback(report))})
            elif args.command == "codex-run":
                from .codex_provider import CodexTransport, run_batch
                if not args.approve_provider or not args.approve_trusted:
                    raise ValueError("Both explicit approvals required")
                approval = engine.approve(args.session, confirmed=args.approve_trusted)
                transport = CodexTransport.create(args.executable, args.codex_home,
                                                  engine.verifier.scratch_root)
                def iteration_finished(state, report):
                    _json({"iteration": state.iteration, "state": state.state,
                           "feedback": json.loads(provider_feedback(report))})
                state = run_batch(engine, args.session, transport, include=args.include,
                                  max_calls=args.max_calls, approved=args.approve_provider,
                                  approval=approval, on_iteration=iteration_finished,
                                  compatibility_confirmed=args.confirm_provider_tested)
                _state(state)
            elif args.command == "provider-check":
                from .codex_provider import CodexTransport, check_provider, ProviderStopped, ProviderUncertain
                transport = CodexTransport.create(args.executable, args.codex_home, engine.verifier.scratch_root)
                try:
                    result = check_provider(store, engine.lock_dir, transport, timeout=args.timeout)
                except ProviderStopped as exc:
                    # These exceptions carry fixed local diagnostics, never CLI output.
                    _json({"preflight_passed": False, "reason": str(exc),
                           "cleanup_uncertain": isinstance(exc, ProviderUncertain),
                           "sandbox_verified": False, "live_inference_verified": False,
                           "inference_requested": False})
                    return 1
                _json(result)
            elif args.command == "provider-check-ack":
                from .codex_provider import acknowledge_provider_probe
                acknowledge_provider_probe(store, engine.lock_dir, confirmed=args.confirm_stopped)
                _json({"acknowledged": True, "sandbox_verified": False})
            elif args.command == "provider-attempts":
                from .codex_provider import AttemptLedger
                _json(AttemptLedger(store).history(args.session))
            elif args.command == "provider-ack":
                from .codex_provider import AttemptLedger
                from .session_lock import session_lock
                with session_lock(engine.lock_dir / "codex-provider.guard"), engine._exclusive(args.session):
                    store.get(args.session)
                    AttemptLedger(store).acknowledge(args.session, args.iteration,
                                                     confirmed=args.confirm_stopped)
                _json({"acknowledged": True, "retry_allowed": False})
            elif args.command == "inspect":
                _json(engine.inspect(args.session))
            elif args.command == "pause":
                _state(engine.pause(args.session))
            elif args.command == "resume":
                _state(engine.resume(args.session))
            elif args.command == "cancel":
                _state(engine.cancel_waiting(args.session))
            elif args.command == "reconcile":
                _state(engine.reconcile(args.session, confirmed=args.confirm))
            elif args.command == "release":
                _json({"released": True, "retained_branch": engine.release(args.session, confirmed=args.confirm)})
        return 0
    except KeyboardInterrupt:
        LOG.error("Interrupted; inspect session before further work")
        return 130
    except (OSError, ValueError, KeyError, ValidationError, yaml.YAMLError, sqlite3.Error,
            RuntimeError, RecursionError) as exc:
        LOG.error("%s", diagnose_error(exc).text())
        return 1
