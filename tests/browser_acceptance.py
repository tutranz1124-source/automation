"""Opt-in real Chromium acceptance on a disposable Git repository."""
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright, expect
import uvicorn

from automation.dashboard import create_app
from automation.demo import _profile, _remove_disposable_tree
from automation.runtime import Runtime
from automation.services import build_engine


def exercise(url, engine, origin, root, baseline):
    errors = []
    external = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            context = browser.new_context(viewport={"width": 1366, "height": 900})
            host = url.split("/#")[0]
            context.grant_permissions(["clipboard-read", "clipboard-write"], origin=host)

            def local_only(route):
                if route.request.url.startswith(host + "/"):
                    route.continue_()
                else:
                    external.append(route.request.url)
                    route.abort()

            context.route("**/*", local_only)
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_default_timeout(30_000)
            expect.set_options(timeout=30_000)

            def ui(name):
                return page.locator("#" + name)

            page.goto(url, wait_until="domcontentloaded")
            expect(ui("connection")).to_have_text("Local · connected")
            assert "#token=" not in page.url
            ui("new-session").click()
            expect(ui("start")).to_be_disabled()
            ui("project-name").fill("Browser fixture")
            ui("project-root").fill(str(origin))
            ui("task").fill("Update src/a.txt to final")
            ui("scope").fill("src/")
            ui("argv").fill(json.dumps(_profile(origin).verification.commands[0].argv))
            ui("policy").select_option("trusted_project")
            expect(ui("start")).to_be_disabled()
            ui("start-approval").check()
            expect(ui("start")).to_be_enabled()
            page.once("dialog", lambda dialog: dialog.accept())
            ui("start").click()
            expect(ui("state")).to_have_text("WAITING FOR PROVIDER")
            expect(ui("generate")).to_be_enabled()
            state = engine.store.list_sessions(limit=1)[0]
            session = state.session_id
            assert state.last_accepted_commit == baseline

            page.locator('[data-control="pause"]').click()
            expect(ui("state")).to_have_text("PAUSED")
            expect(ui("manual-workflow")).to_be_hidden()
            page.locator('[data-control="resume"]').click()
            expect(ui("state")).to_have_text("WAITING FOR PROVIDER")
            expect(ui("generate")).to_be_enabled()
            ui("context-settings").locator("summary").click()
            ui("suggest-context").click()
            expect(ui("suggestion-list").get_by_text("src/a.txt", exact=True)).to_be_visible()
            expect(ui("use-suggestions")).to_be_enabled()
            ui("deselect-suggestions").click()
            expect(ui("use-suggestions")).to_be_disabled()
            ui("select-suggestions").click()
            ui("use-suggestions").click()
            expect(ui("include")).to_have_value("src/a.txt")
            ui("manual-format").select_option("bundle")
            ui("generate").click()
            expect(ui("copy-prompt")).to_be_enabled()
            prompt = ui("prompt-output").input_value()
            payload = json.loads(prompt.split("\n\n", 1)[1])
            assert payload["selected_source_files"] == {"src/a.txt": "original\n"}
            assert payload["session_id"] == session
            ui("copy-prompt").click()
            expect(ui("message")).to_have_text("Copied locally. Review before sharing.")
            copied = page.evaluate("navigator.clipboard.readText()")
            # Windows native clipboard may convert LF separators to CRLF.
            # Preserve strict content equality, including JSON-escaped source text.
            comparable = copied.replace("\r\n", "\n") if os.name == "nt" else copied
            assert comparable == prompt, (
                f"Clipboard content mismatch: expected={len(prompt)}, "
                f"copied={len(copied)}, normalized={len(comparable)}, "
                f"CRLF={copied.count(chr(13) + chr(10))}"
            )

            envelope = dict(payload["response_template"]["envelope"])
            envelope.update(decision="DONE", summary="Browser fixture update",
                            expected_files=["src/a.txt"])
            patch = ("diff --git a/src/a.txt b/src/a.txt\n"
                     "--- a/src/a.txt\n+++ b/src/a.txt\n@@ -1 +1 @@\n"
                     "-original\n+final\n")
            bundle = root / "response.json"
            bundle.write_text(json.dumps({"envelope": envelope, "patch": patch}), encoding="utf-8")
            ui("envelope").set_input_files(str(bundle))
            expect(ui("submit")).to_be_disabled()
            ui("preview-patch").click()
            expect(ui("patch-summary")).to_contain_text("1 declared files")
            expect(ui("patch-preview")).to_contain_text("+final")
            expect(ui("submit")).to_be_disabled()
            ui("submit-approval").check()
            ui("submit").click()
            expect(ui("state")).to_have_text("COMPLETED")
            expect(ui("feedback-summary")).to_contain_text("Verification: pass")
            final = engine.store.get(session)
            assert final.last_accepted_commit != baseline
            assert engine.store.get_report(session, 1).verification_status == "pass"
            workspace = engine.manager.worktrees / final.worktree_id
            assert (workspace / "src" / "a.txt").read_bytes() == b"final\n"

            ui("preview-handoff").click()
            expect(ui("download-handoff")).to_be_enabled()
            with page.expect_download() as event:
                ui("download-handoff").click()
            result = root / "accepted.patch"
            event.value.save_as(str(result))
            assert b"-original\n+final\n" in result.read_bytes()
            ui("maintenance").locator("summary").click()
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator('[data-control="release"]').click()
            expect(ui("message")).not_to_have_text("Working locally…")
            assert not workspace.exists()
            assert engine.store.get_release(session)["status"] == "completed"

            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors, errors
            assert not external, "Unexpected external browser request"
            context.close()
        finally:
            browser.close()


def run(root):
    origin = root / "origin"
    origin.mkdir()
    engine = build_engine(Runtime.initialize(root / "runtime"))
    git = engine.manager.git
    git.run(origin, "init", "--quiet", "--template=")
    git.run(origin, "config", "--local", "user.name", "Browser Fixture")
    git.run(origin, "config", "--local", "user.email", "fixture@localhost.invalid")
    git.run(origin, "config", "--local", "core.autocrlf", "false")
    (origin / "src").mkdir()
    source = origin / "src" / "a.txt"
    source.write_bytes(b"original\n")
    git.run(origin, "add", "--", "src/a.txt")
    git.run(origin, "commit", "--quiet", "-m", "Browser baseline")
    baseline = git.head(origin)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        port = sock.getsockname()[1]
        app = create_app(engine, port=port)
        server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=port, proxy_headers=False,
            access_log=False, log_level="warning", lifespan="off"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("Fixture server did not start")
                time.sleep(0.05)
            exercise(app.state.launch_url, engine, origin, root, baseline)
        finally:
            server.should_exit = True
            thread.join(timeout=20)
            if thread.is_alive():
                raise RuntimeError("Fixture server did not stop")
    assert source.read_bytes() == b"original\n"
    assert git.head(origin) == baseline
    assert git.clean(origin, include_ignored=True)


if __name__ == "__main__":
    root = Path(tempfile.mkdtemp(prefix="automation-browser-")).resolve(strict=True)
    try:
        run(root)
        print("Browser acceptance passed.")
    finally:
        _remove_disposable_tree(root)
