"""Exercise the complete demo session lifecycle using installed puzzle modules."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode

from playwright.sync_api import sync_playwright
from sqlalchemy import func, select

from qa_runtime import qa_directory

root = qa_directory("demo-mode")
(root / 'demo.sqlite').unlink(missing_ok=True)
port = os.environ.get("PUZZARY_DEMO_QA_PORT", "8947")
base = f"http://127.0.0.1:{port}"
os.environ.update({
    "APP_BASE_URL": base,
    "DATABASE_URL": f"sqlite:///{(root / 'demo.sqlite').as_posix()}",
    "SESSION_SECRET": "isolated-demo-test-secret",
    "UPLOAD_DIR": str(root / "uploads"),
})

from app import demo_mode
from app.database import SessionLocal
from app.main import hash_password, set_app_setting
from app.models import (
    DemoSession, DemoStartWindow, EarnedReward, PermissionRole, PushDelivery, Puzzle,
    PuzzleActivityEvent, PuzzleAttempt, PuzzleProgress, PuzzleSeries, PuzzleSeriesEntry, User,
)
from app.permissions import initialize_permissions
from app.puzzles import get_puzzle_type
from app.schema_migrations import upgrade_database


def add_sample(db, puzzle_id, kind, owner, **attributes):
    module = get_puzzle_type(kind)
    item = module.generator("Demo test", "easy", None, "demo-qa", {"grid_size": 4} if kind == "sudoku" else {})
    puzzle = Puzzle(
        id=puzzle_id, puzzle_type=kind, title=puzzle_id, theme="", difficulty="easy",
        created_by_id=owner.id, prompt=item.prompt, print_payload=item.print_payload,
        play_payload=item.play_payload, solution_payload={**item.solution_payload, "private_marker": "NEVER_DEMO_SECRET"},
        puzzle_metadata=item.metadata, **attributes,
    )
    db.add(puzzle)
    return puzzle


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def csrf(response):
    token = re.search(r'name="csrf" value="([^"]+)"', response.text())
    assert token, response.url
    return token[1]


def post(client, path, form):
    return client.post(base + path, data=urlencode(form, doseq=True), max_redirects=0,
                       headers={"Content-Type": "application/x-www-form-urlencoded"})


def api_path(page, operation="progress"):
    path = page.locator("[data-demo-play]").get_attribute("data-demo-progress")
    if operation == "actions":
        path = path.replace("/progress?", "/actions?")
    return base + path


upgrade_database()
with SessionLocal() as db:
    initialize_permissions(db)
    admin_role = db.scalar(select(PermissionRole).where(PermissionRole.name == "Admin"))
    admin = User(
        display_name="Demo QA Administrator", display_name_normalized="demo qa administrator",
        password_hash=hash_password("Demo-QA-Password-123"),
        permissions_initialized=True, is_admin=True, is_active=True, roles=[admin_role],
    )
    manager = User(
        display_name="Demo QA Plugin Manager", display_name_normalized="demo qa plugin manager",
        password_hash=hash_password("Demo-QA-Password-123"),
        permissions_initialized=True, is_active=True, permission_overrides={"plugins.manage": True, "library.view": True},
    )
    db.add_all([admin, manager])
    db.flush()
    admin_id = admin.id
    sudoku = add_sample(db, "demo-sudoku", "sudoku", admin)
    add_sample(db, "demo-mines", "minesweeper", admin)
    add_sample(db, "hidden-demo", "sudoku", admin).puzzle_metadata = {"visibility": "unlisted"}
    add_sample(db, "draft-demo", "sudoku", admin).puzzle_metadata = {"draft": True}
    add_sample(db, "protected-demo", "sudoku", admin, access_password_hash="protected")
    add_sample(db, "scheduled-demo", "sudoku", admin, publish_at=demo_mode.now() + timedelta(days=1))
    add_sample(db, "unselected-demo", "sudoku", admin)
    add_sample(db, "series-demo", "sudoku", admin)
    add_sample(db, "unsupported-demo", "nonogram", admin)
    series = PuzzleSeries(id="demo-test-series", title="Demo test series", created_by_id=admin.id)
    db.add(series)
    db.flush()
    db.add(PuzzleSeriesEntry(series_id=series.id, puzzle_id="series-demo", position=1))
    empty = next(f"{x},{y}" for y, row in enumerate(sudoku.print_payload["grid"])
                 for x, value in enumerate(row) if not value)
    db.add(PuzzleProgress(user_id=admin.id, puzzle_id=sudoku.id, progress_payload={"answers": {empty: "3"}}))
    db.add(DemoSession(key="expired-before-restart", run="stale", expires_at=demo_mode.now()-timedelta(minutes=1),
                       actions=0, burst_window=0, burst_actions=0, progress={"expired": {}}))
    db.add(DemoStartWindow(key="expired-window", ends_at=demo_mode.now()-timedelta(minutes=1), starts=1))
    set_app_setting(db, "setup_status", "complete")
    set_app_setting(db, "setup_step", "complete")
    tracked = (User, Puzzle, PuzzleProgress, PuzzleAttempt, PuzzleActivityEvent, EarnedReward, PushDelivery)
    db.flush()
    initial_counts = {model: count(db, model) for model in tracked}
    solution = {f'{x},{y}': str(value) for y, row in enumerate(sudoku.solution_payload['grid'])
                for x, value in enumerate(row) if not sudoku.print_payload['grid'][y][x]}
    db.commit()

server = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", port, "--no-access-log"],
    cwd=Path(__file__).resolve().parents[1],
)
try:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        desktop = browser.new_context()
        mobile = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        admin_browser = browser.new_context()
        restricted = browser.new_context()
        for _ in range(100):
            try:
                if desktop.request.get(base + "/health").ok:
                    break
            except Exception:
                time.sleep(.1)
        else:
            raise RuntimeError("Demo test server did not start")
        for _ in range(40):
            with SessionLocal() as db:
                if count(db, DemoSession) == count(db, DemoStartWindow) == 0:
                    break
            time.sleep(.1)
        else:
            raise AssertionError("Startup failed to remove expired demo data")

        assert "Try Demo" not in desktop.request.get(base + "/login").text()
        assert desktop.request.get(base + "/demo").status == 404
        assert post(desktop.request, "/demo/start", {"csrf": ""}).status == 403
        for context, username in ((admin_browser, "Demo QA Administrator"), (restricted, "Demo QA Plugin Manager")):
            assert post(context.request, "/login", {"username": username, "password": "Demo-QA-Password-123"}).status == 303
        assert restricted.request.get(base + "/admin/settings/demo").status == 403
        settings_url = base + "/admin/settings/demo"
        initial = admin_browser.request.get(settings_url)
        assert initial.ok
        for disallowed in ("hidden-demo", "draft-demo", "protected-demo", "scheduled-demo", "series-demo", "unsupported-demo"):
            assert f'value="{disallowed}"' not in initial.text()
        form = {"csrf": csrf(initial), "enabled": "true", "puzzle_ids": ["demo-sudoku", "demo-mines"],
                "ttl_minutes": "5", "active_limit": "2", "starts_per_minute": "2", "action_limit": "20",
                "account_prompt": "true"}
        invalid = post(admin_browser.request, "/admin/settings/demo", {**form, "puzzle_ids": "protected-demo"})
        assert invalid.status == 422
        saved = post(admin_browser.request, "/admin/settings/demo", form)
        assert saved.status == 303, (saved.status, re.findall(r'role="alert">([^<]+)', saved.text()))

        for context in (desktop, mobile):
            page = context.new_page()
            page.set_default_timeout(8000)
            page.goto(base + "/login")
            page.get_by_role("button", name="Try Demo").click()
            page.wait_for_url("**/demo")
            assert page.get_by_role("heading", name="Demo Mode").is_visible()
            assert page.get_by_role("link", name="demo-sudoku").is_visible()
            assert page.get_by_role("link", name="demo-mines").is_visible()
            assert page.get_by_role("link", name="unselected-demo").count() == 0
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            page.get_by_role("link", name="demo-sudoku").click()
            assert page.get_by_role("button", name="Check", exact=True).is_visible()
            assert "NEVER_DEMO_SECRET" not in page.content()
        page, phone = desktop.pages[0], mobile.pages[0]
        desktop_field = page.locator(f'input[data-key="{empty}"]')
        with page.expect_response(lambda response: "/api/demo/puzzles/demo-sudoku/progress" in response.url) as write:
            desktop_field.fill("2")
        assert write.value.ok, write.value.status
        page.reload()
        assert desktop_field.input_value() == "2"
        assert phone.locator(f'input[data-key="{empty}"]').input_value() == ""
        solved = desktop.request.post(api_path(page, "actions"), data={"kind": "check", "changes": solution})
        assert solved.ok and solved.json()["complete"] is True, solved.status
        assert "found_count" not in solved.json()
        page.reload()
        assert page.get_by_text("Demo puzzle complete.", exact=True).is_visible()

        assert desktop.request.get(base + "/api/puzzles/demo-sudoku/progress").status == 401
        assert desktop.request.get(base + "/admin/settings/demo", max_redirects=0).status in (303, 403)
        assert desktop.request.get(base + "/account", max_redirects=0).status in (303, 403)
        for puzzle_id in ("unselected-demo", "hidden-demo", "protected-demo", "series-demo"):
            assert desktop.request.get(base + "/demo/puzzles/" + puzzle_id).status == 404
        assert mobile.request.post(api_path(page), data={"answers": {empty: "1"}}).status == 409
        assert desktop.request.post(api_path(page, "actions"), data={"kind": "reveal"}).status == 403
        restricted_request = desktop.request.post(
            api_path(page), data={"answers": {empty: "1"}}, headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert restricted_request.status == 403
        assert desktop.request.post(api_path(page), data={"answers": {"oversize": "x" * 100000}}).status == 413
        assert desktop.request.post(api_path(page), form={"answers": "unsupported"}).status == 415

        mobile.pages[0].get_by_role("link", name="Demo library").click()
        mobile.pages[0].get_by_role("link", name="demo-mines").click()
        mine = mobile.pages[0]
        mine.get_by_role("button", name="Flag", exact=True).click()
        with mine.expect_response(lambda response: "/api/demo/puzzles/demo-mines/actions" in response.url) as flag:
            mine.get_by_role("gridcell").first.click()
        assert flag.value.ok, flag.value.text()
        mine.reload()
        assert "flagged" in mine.get_by_role("gridcell").first.get_attribute("aria-label")

        old_path = api_path(page)
        page.get_by_role("button", name="Reset Demo", exact=True).click()
        page.get_by_role("link", name="demo-sudoku").click()
        assert desktop_field.input_value() == ""
        assert desktop.request.post(old_path, data={"answers": {empty: "1"}}).status == 409
        with SessionLocal.begin() as db:
            session = db.scalar(select(DemoSession).where(DemoSession.run == api_path(page).split("run=")[1]))
            session.actions = 20
        assert desktop.request.post(api_path(page), data={"answers": {empty: "1"}}).status == 429

        third = browser.new_context()
        client = third.request
        assert post(client, "/demo/start", {"csrf": csrf(client.get(base + "/login"))}).status == 429
        old_cookie = desktop.cookies()
        page.get_by_role("button", name="Exit Demo", exact=True).click()
        assert page.url == base + "/login"
        # Exiting releases capacity but preserves the IP admission quota.
        for _ in range(4):
            attempted = post(client, "/demo/start", {"csrf": csrf(client.get(base + "/login"))})
            if attempted.status == 429:
                break
            assert attempted.status == 303
            assert post(client, "/demo/exit", {"csrf": csrf(client.get(base + "/demo"))}).status == 303
        else:
            raise AssertionError("Repeated starts bypassed the IP quota.")
        third.add_cookies(old_cookie)
        assert third.request.get(base + "/demo/puzzles/demo-sudoku", max_redirects=0).status == 303

        path = api_path(mine, "actions")
        with SessionLocal.begin() as db:
            session = db.scalar(select(DemoSession).where(DemoSession.run == path.split("run=")[1]))
            session.expires_at = demo_mode.now() - timedelta(seconds=1)
        assert mobile.request.post(path, data={"kind": "check"}).status == 401
        demo_mode.cleanup_expired()
        with SessionLocal() as db:
            assert count(db, DemoSession) == 0
            assert {model: count(db, model) for model in tracked} == initial_counts
            assert db.scalar(select(PuzzleProgress).where(PuzzleProgress.user_id == admin_id)).progress_payload == {
                "answers": {empty: "3"},
            }

        with SessionLocal.begin() as db:
            for row in db.scalars(select(DemoStartWindow)):
                row.ends_at = demo_mode.now() - timedelta(seconds=1)
        mobile.pages[0].goto(base + "/login")
        mobile.pages[0].get_by_role("button", name="Try Demo").click()
        assert mobile.pages[0].get_by_role("button", name="Exit Demo").is_visible()
        disabled = post(admin_browser.request, "/admin/settings/demo", {**form, "enabled": "false"})
        assert disabled.status == 303
        assert mobile.request.get(base + "/demo").status == 404
        assert "Try Demo" not in mobile.request.get(base + "/login").text()
        with SessionLocal() as db:
            assert count(db, DemoSession) == 0
        browser.close()
finally:
    server.terminate()
    server.wait(timeout=15)

print("Demo setup, expiry, quotas, isolated progress, responsive play and permission boundaries passed.")
