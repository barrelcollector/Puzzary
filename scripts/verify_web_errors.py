"""Exercise browser form recovery and API error compatibility against isolated data."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

from qa_runtime import qa_directory

root = qa_directory("web-errors")
database = root / "web-errors.sqlite"
database.unlink(missing_ok=True)
requests = root / "update-requests"
status_dir = root / "update-status"
requests.mkdir(exist_ok=True)
status_dir.mkdir(exist_ok=True)
(requests / "request.json").unlink(missing_ok=True)
(status_dir / "status.json").write_text(json.dumps({"phase": "idle", "heartbeat": int(time.time())}), encoding="utf-8")
updater_env = {"PUZZARY_CORE_UPDATE_REQUESTS": str(requests), "PUZZARY_CORE_UPDATE_STATUS": str(status_dir)}
test_release = "v999.0.0-beta.1"
os.environ.update(updater_env | {
    "DATABASE_URL": f"sqlite:///{database.as_posix()}",
    "APP_BASE_URL": "http://127.0.0.1:8831",
    "SESSION_SECRET": "isolated-web-error-test",
    "UPLOAD_DIR": str(root / "uploads"),
})

from playwright.sync_api import Error, expect, sync_playwright
from sqlalchemy import func, select

from app.database import Base, SessionLocal, engine
from app.main import hash_password, issue_api_token
from app.models import AppSetting, Puzzle, User


Base.metadata.create_all(engine)
with SessionLocal() as db:
    admin = User(display_name="QA admin", is_admin=True, is_active=True, password_hash=hash_password("Admin-pass-123"))
    player = User(
        display_name="QA player", is_active=True, password_hash=hash_password("Player-pass-123"),
        email="player@example.test", email_normalized="player@example.test",
    )
    delegated = User(
        display_name="QA delegated manager", is_active=True, password_hash=hash_password("Manager-pass-123"),
        permissions_initialized=True,
        permission_overrides={"roles.manage": True, "users.disable": True, "users.view": True},
    )
    db.add_all([admin, player, delegated])
    db.add(AppSetting(key="core_update_cache", value=json.dumps({
        "checked": int(time.time()), "attempted": int(time.time()),
        "releases": {"stable": "", "prerelease": test_release},
    })))
    db.flush()
    admin_id, player_id = admin.id, player.id
    db.add(Puzzle(
        id="retained-puzzle", puzzle_type="history_fixture", title="Retained puzzle",
        difficulty="easy", theme="", created_by_id=player_id,
        play_payload={}, print_payload={}, solution_payload={},
    ))
    admin_token = issue_api_token(db, admin)
    player_token = issue_api_token(db, player)
    db.commit()

base = "http://127.0.0.1:8831"
server = subprocess.Popen([sys.executable, "-c", """
import uvicorn
from app.main import app

@app.get("/qa-broken-page")
async def broken_page():
    raise RuntimeError("secret-error-value")

uvicorn.run(app, host="127.0.0.1", port=8831, access_log=False)
"""], stdout=subprocess.DEVNULL)

try:
    with sync_playwright() as playwright:
        api = playwright.request.new_context(base_url=base, extra_http_headers={
            "Authorization": f"Bearer {admin_token}", "Accept": "text/html",
        })
        website = playwright.request.new_context(base_url=base, extra_http_headers={"Accept": "text/html"})
        for _ in range(120):
            try:
                if website.get("/health").ok:
                    break
            except Error:
                pass
            time.sleep(0.1)
        else:
            raise AssertionError("QA server did not start")

        missing = website.get("/page-does-not-exist")
        assert missing.status == 404 and "<h1>Page not found</h1>" in missing.text()
        broken = website.get("/qa-broken-page")
        assert broken.status == 500 and "Something went wrong" in broken.text()
        assert "Reference" in broken.text() and "secret-error-value" not in broken.text()
        missing_api = api.get("/api/page-does-not-exist")
        assert missing_api.status == 404 and missing_api.json() == {"detail": "Not Found"}
        invalid_api = api.post("/api/puzzles/manual", data={"puzzle_type": {}})
        assert invalid_api.status == 422 and "detail" in invalid_api.json()

        browser = playwright.chromium.launch()
        context = browser.new_context(base_url=base, viewport={"width": 390, "height": 844})
        page = context.new_page()
        page.goto("/login")
        page.get_by_label("Username or email").fill("QA admin")
        page.get_by_label("Password", exact=True).fill("wrong-password")
        page.get_by_role("button", name="Log in").click()
        expect(page.get_by_role("alert")).to_contain_text("Invalid username or password")
        expect(page.get_by_label("Username or email")).to_have_value("QA admin")
        expect(page.get_by_label("Password", exact=True)).to_have_value("")
        page.get_by_label("Password", exact=True).fill("Admin-pass-123")
        page.get_by_role("button", name="Log in").click()
        page.wait_for_url("**/library")

        update_page = "/admin/settings/core-updates"
        page.goto(update_page)
        expect(page.get_by_label("Release channel")).to_have_value("stable")
        page.get_by_label("Release channel").select_option("prerelease")
        with page.expect_response(lambda response: response.url.endswith(update_page) and response.request.method == "POST") as saved:
            with page.expect_event("framenavigated", predicate=lambda frame: frame == page.main_frame and frame.url.endswith(update_page)):
                page.get_by_role("button", name="Save update preferences").click()
        assert saved.value.ok
        page.goto(update_page)
        expect(page.get_by_label("Release channel")).to_have_value("prerelease")
        install_path = "/api/core/updates/install"
        assert website.post(install_path, data={"target": test_release}).status == 401
        player_headers = {"Authorization": f"Bearer {player_token}"}
        assert website.post(install_path, data={"target": test_release}, headers=player_headers).status == 403
        assert api.post(install_path, data={"target": "v999.0.0-beta.2"}).status == 409
        with page.expect_response(lambda response: response.url.endswith(update_page) and response.request.method == "POST") as queued:
            with page.expect_event("framenavigated", predicate=lambda frame: frame == page.main_frame and frame.url.endswith(update_page)):
                page.get_by_role("button", name=f"Install update {test_release}").click()
        assert queued.value.ok
        page.goto(update_page)
        expect(page.get_by_role("status")).to_contain_text("The update is queued")
        expect(page.get_by_role("button", name=f"Install update {test_release}")).to_have_count(0)
        record = json.loads((requests / "request.json").read_text(encoding="utf-8"))
        assert record["tag"] == test_release and len(record["id"]) == 32
        assert api.post(install_path, data={"target": test_release}).status == 409
        assert api.get("/api/core/updates").json()["installer"]["busy"]
        assert json.loads((requests / "request.json").read_text(encoding="utf-8")) == record

        page.goto("/admin/users")
        page.get_by_role("button", name="Add user").click()
        dialog = page.get_by_role("dialog")
        expect(dialog.get_by_text("Use at least 10 characters", exact=False)).to_be_visible()
        dialog.locator('input[name="display_name"]').fill("Saved form")
        dialog.get_by_label("Email", exact=True).fill("new@example.test")
        password = dialog.get_by_label("Temporary password")
        password.fill("short")
        dialog.get_by_role("button", name="Create User").click()
        expect(dialog.get_by_role("alert")).to_contain_text("Use at least 10 characters")
        expect(dialog.locator('input[name="display_name"]')).to_have_value("Saved form")
        expect(dialog.get_by_label("Email", exact=True)).to_have_value("new@example.test")
        expect(password).to_have_value("")
        expect(password).to_have_attribute("aria-invalid", "true")
        password.fill("Working-password-123")
        dialog.get_by_role("button", name="Create User").click()
        expect(page.get_by_role("link", name="Saved form", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Copy link")).to_be_hidden()

        page = context.new_page()
        page.goto("/admin/users")
        page.get_by_role("button", name="Add user").click()
        dialog = page.get_by_role("dialog")
        dialog.locator('input[name="display_name"]').fill("Setup link account")
        dialog.get_by_role("button", name="Create User").click()
        expect(page.get_by_role("heading", name="Registration invitation link")).to_be_visible()
        expect(page.get_by_role("button", name="Copy link")).to_be_visible()
        expect(page.locator("[data-setup-user]")).to_have_text("Setup link account")

        native_failure = context.request.post("/admin/users", form={
            "display_name": "Native retry", "email": "native@example.test", "password": "short!",
        }, headers={"Accept": "text/html"})
        assert native_failure.status == 400
        assert "Native retry" in native_failure.text() and "Use at least 10 characters" in native_failure.text()
        assert "short!" not in native_failure.text()

        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto("/admin/settings")
        settings = page.locator('form[action="/admin/settings"]')
        public_url = settings.locator('input[name="public_base_url"]')
        public_url.fill("https://example.test/invalid-path")
        settings.get_by_role("button", name="Save settings").click()
        expect(settings.get_by_role("alert")).to_contain_text("Base URL must be")
        expect(public_url).to_have_value("https://example.test/invalid-path")

        with SessionLocal() as db:
            initial_puzzles = db.scalar(select(func.count(Puzzle.id)))
        form_headers = {"X-Puzzary-Web-Form": "1", "Accept": "application/json"}
        malformed = context.request.post("/admin/generate", form={"bank_id": "NaN"}, headers=form_headers)
        assert malformed.status == 422
        assert malformed.json()["errors"] == [{"field": "bank_id", "message": "Enter a valid value."}]
        schedule = datetime.now(timezone.utc) + timedelta(days=2)
        bad_schedule = context.request.post("/web/puzzles/generate", form={
            "puzzle_type": "maze", "publish_at": schedule.isoformat(),
            "auto_archive_at": (schedule - timedelta(days=1)).isoformat(),
        }, headers=form_headers)
        assert bad_schedule.status == 422 and bad_schedule.json()["errors"][0]["field"] == "auto_archive_at"
        with SessionLocal() as db:
            assert db.scalar(select(func.count(Puzzle.id))) == initial_puzzles

        old_import = context.request.post("/admin/puzzles/import", form={
            "source_text": "{invalid JSON", "source_api_token": "specific-secret-to-omit",
            "dry_run": "false", "duplicate_policy": "copy",
        })
        assert old_import.ok and "not valid JSON" in old_import.text()
        assert "{invalid JSON" in old_import.text() and "specific-secret-to-omit" not in old_import.text()

        page.route("**/admin/settings", lambda route: route.abort() if route.request.method == "POST" else route.continue_())
        settings.get_by_role("button", name="Save settings").click()
        expect(settings.get_by_role("alert")).to_contain_text("Check your connection")
        expect(public_url).to_have_value("https://example.test/invalid-path")
        page.unroute("**/admin/settings")
        context.clear_cookies()
        settings.get_by_role("button", name="Save settings").click()
        expect(settings.get_by_role("alert")).to_contain_text("Your session expired")
        expect(settings.get_by_role("link", name="Sign in in a new tab")).to_be_visible()
        assert page.url.endswith("/admin/settings")

        context.request.post("/login", form={"username": "QA player", "password": "Player-pass-123"})
        denied = context.request.get("/admin/users", headers={"Accept": "text/html"})
        assert denied.status == 403 and "<h1>Access denied</h1>" in denied.text()
        assert context.request.delete(f"/api/users/{player_id}").status == 403
        assert api.delete(f"/api/users/{admin_id}").status == 409
        operator = playwright.request.new_context(base_url=base)
        operator.post("/login", form={"username": "QA delegated manager", "password": "Manager-pass-123"})
        last_admin = operator.delete(f"/api/users/{admin_id}")
        assert last_admin.status == 409 and "one active administrator" in last_admin.json()["detail"]
        assert api.get("/api/account/stats").ok
        former_session = playwright.request.new_context(base_url=base)
        former_session.post("/login", form={"username": "QA player", "password": "Player-pass-123"})
        assert former_session.get("/library", max_redirects=0).ok

        context.request.post("/login", form={"username": "QA admin", "password": "Admin-pass-123"})
        page.goto(f"/admin/users/{player_id}")
        page.get_by_text("Delete user", exact=True).filter(visible=True).first.click()
        deletion = page.locator(f'form[action="/admin/users/{player_id}/delete"]')
        csrf = deletion.locator('input[name="csrf_token"]').input_value()
        assert context.request.post(f"/admin/users/{player_id}/delete", headers=form_headers,
                                    form={"confirmed": "true"}).status == 403
        assert context.request.post(f"/admin/users/{player_id}/delete", headers=form_headers,
                                    form={"csrf_token": csrf}).status == 422
        deletion.get_by_role("checkbox").check()
        deletion.get_by_role("button", name="Delete user", exact=True).click()
        expect(page.get_by_text("User deleted.", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="QA player", exact=True)).to_have_count(0)
        assert api.delete(f"/api/users/{player_id}").status == 404
        assert context.request.get(f"/admin/users/{player_id}").status == 404
        assert context.request.post(f"/admin/users/{player_id}", form={"is_active": "on"}).status == 404
        former_api = playwright.request.new_context(base_url=base, extra_http_headers={"Authorization": f"Bearer {player_token}"})
        assert former_api.get("/api/account/stats").status == 401
        assert former_session.get("/library", max_redirects=0).status == 303
        with SessionLocal() as db:
            deleted = db.get(User, player_id)
            assert deleted.is_deleted and not deleted.is_active
            assert not deleted.email and not deleted.password_hash and not deleted.api_token_hash
            assert db.get(Puzzle, "retained-puzzle").created_by_id == player_id
        replacement = api.post("/api/users", data={"display_name": "QA player", "email": "player@example.test"})
        assert replacement.ok and replacement.json()["id"] != player_id
        assert api.delete(f"/api/users/{replacement.json()['id']}").status == 204
        browser.close()
finally:
    server.terminate()
    server.wait(timeout=15)

print("PASS: browser error recovery, protected account deletion, retained puzzles, and API compatibility")
