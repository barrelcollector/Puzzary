"""Check the web and API lifecycle of collections against isolated puzzle data."""
import base64
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import os
import socket
import subprocess
import sys
import time

from qa_runtime import qa_directory

root = qa_directory("puzzle-collections")
database = root / "collections.sqlite"
database.unlink(missing_ok=True)
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
base = f"http://127.0.0.1:{port}"
os.environ.update({
    "DATABASE_URL": os.getenv("PUZZARY_COLLECTIONS_TEST_DATABASE", f"sqlite:///{database.as_posix()}"),
    "APP_BASE_URL": base,
    "SESSION_SECRET": "isolated-collections-test", "UPLOAD_DIR": str(root / "uploads"),
})

from itsdangerous import TimestampSigner
from PIL import Image
from playwright.sync_api import Error, expect, sync_playwright
from sqlalchemy import inspect

from app.database import SessionLocal, engine
from app.main import SESSION_SECRET, hash_password, issue_api_token
from app.models import AppSetting, Puzzle, PuzzleAttempt, PuzzleSeries, PuzzleSeriesEntry, PuzzleTag, User
from app.permissions import initialize_permissions
from app.puzzles import get_puzzle_type
from app.schema_migrations import upgrade_database


def session_cookie(user):
    state = {"user_id": user.id, "session_version": 1}
    return TimestampSigner(SESSION_SECRET).sign(base64.b64encode(json.dumps(state).encode())).decode()


def require_status(response, status):
    assert response.status == status, (response.url, response.status, response.text()[:650])
    return response


def add_puzzle(db, puzzle_id, kind="maze", **fields):
    generated = get_puzzle_type(kind).generator("General", "easy", None, puzzle_id, None)
    db.add(Puzzle(
        id=puzzle_id, puzzle_type=kind, title=f"Fixture {puzzle_id}", theme="Collections test", difficulty="easy",
        prompt=generated.prompt, print_payload=generated.print_payload, play_payload=generated.play_payload,
        solution_payload=generated.solution_payload, **fields,
    ))


assert not inspect(engine).get_table_names(), "Use an empty, disposable test database."
upgrade_database()
with SessionLocal() as db:
    owner = User(display_name="Collections Owner", is_admin=True, password_hash=hash_password("Collections-owner-123"))
    player = User(display_name="Collections Player")
    outsider = User(display_name="Collections Outsider")
    tag = PuzzleTag(name="Weekend", slug="weekend")
    db.add_all([owner, player, outsider, tag, AppSetting(key="setup_status", value="complete")])
    db.commit()
    initialize_permissions(db)
    owner_cookie = session_cookie(owner)
    player_cookie = session_cookie(player)
    owner_token, player_token, outsider_token = [issue_api_token(db, user) for user in (owner, player, outsider)]
    player_id, tag_id = player.id, tag.id
    for puzzle_id in ("maze", "hidden-later", "delete-later", "prerequisite"):
        add_puzzle(db, puzzle_id)
    add_puzzle(db, "sudoku", "sudoku")
    add_puzzle(db, "hidden", puzzle_metadata={"visibility": "unlisted"})
    add_puzzle(db, "password", access_password_hash=hash_password("Puzzle-test-123"))
    add_puzzle(db, "draft", puzzle_metadata={"draft": True})
    add_puzzle(db, "scheduled", publish_at=datetime.now(timezone.utc) + timedelta(days=1))
    add_puzzle(db, "archived", archived_at=datetime.now(timezone.utc))
    add_puzzle(db, "due-archive", auto_archive_at=datetime.now(timezone.utc) - timedelta(days=1))
    series = PuzzleSeries(id="collections-series", title="Sequential series", require_previous=True, created_by_id=owner.id)
    db.add(series)
    db.flush()
    db.add_all([
        PuzzleSeriesEntry(series_id=series.id, puzzle_id="prerequisite", position=1),
        PuzzleSeriesEntry(series_id=series.id, puzzle_id="sudoku", position=2),
    ])
    db.commit()

server = subprocess.Popen([
    sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--no-access-log",
])
try:
    with sync_playwright() as pw:
        anonymous = pw.request.new_context(base_url=base)
        owner_api, player_api, outsider_api = [
            pw.request.new_context(base_url=base, extra_http_headers={"Authorization": f"Bearer {token}"})
            for token in (owner_token, player_token, outsider_token)
        ]
        for _ in range(120):
            try:
                if anonymous.get("/health").ok:
                    break
            except Error:
                pass
            time.sleep(0.1)
        else:
            raise RuntimeError("Collection QA server did not start")

        require_status(anonymous.get("/api/collections"), 401)
        openapi = require_status(anonymous.get("/openapi.json"), 200).json()
        assert {"HTTPBearer": []} in openapi["paths"]["/api/collections"]["get"]["security"]
        key_api = pw.request.new_context(base_url=base, extra_http_headers={"X-Puzzary-API-Token": player_token})
        require_status(key_api.get("/api/collections"), 200)
        key_api.dispose()
        require_status(player_api.post("/api/collections", data={"title": "Unauthorized collection"}), 403)
        browser = pw.chromium.launch()
        owner_web = browser.new_context(base_url=base, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        owner_web.add_cookies([{"name": "session", "value": owner_cookie, "url": base}])
        page = owner_web.new_page()
        page.set_default_timeout(8000)
        require_status(page.goto("/library"), 200)
        page.get_by_role("link", name="Collections", exact=True).tap()
        page.get_by_role("link", name="New collection").tap()
        page.get_by_label("Name", exact=True).fill("Weekend mix")
        page.get_by_label("Description", exact=True).fill("A mix of puzzles")
        page.get_by_label("Visibility", exact=True).select_option("public")
        page.get_by_label("Tags", exact=True).select_option(str(tag_id))
        page.get_by_role("button", name="Create collection").tap()
        page.wait_for_url("**/collections/*/edit")
        public_path = page.url.removeprefix(base).removesuffix("/edit")
        public = "/api" + public_path
        expect(page.get_by_role("heading", name="Edit collection")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.get_by_label("Choose a puzzle").select_option("maze")
        page.get_by_role("button", name="Add puzzle", exact=True).tap()
        expect(page.get_by_role("button", name="Remove Fixture maze")).to_be_visible()
        require_status(owner_web.request.post(public_path + "/entries", form={"action": "add", "puzzle": "sudoku"}), 403)

        for puzzle in ("sudoku", "hidden-later", "delete-later"):
            require_status(owner_api.post(public + "/entries", data={"puzzle_id": puzzle}), 204)
        for puzzle in ("hidden", "password", "draft", "scheduled", "archived", "due-archive"):
            require_status(owner_api.post(public + "/entries", data={"puzzle_id": puzzle}), 404)
        require_status(owner_api.post(public + "/entries", data={"puzzle_id": "maze"}), 409)
        require_status(player_api.post(public + "/entries", data={"puzzle_id": "maze"}), 403)
        assert not any(row["id"] in {"hidden", "password", "draft", "scheduled", "archived", "due-archive"}
                       for row in owner_api.get(public + "/edit").json()["choices"])
        require_status(player_api.get(public + "/edit"), 403)

        page.reload()
        page.get_by_role("button", name="Move Fixture sudoku up").tap()
        page.wait_for_url("**/edit#entries")
        expect(page.locator("#entries li").first).to_contain_text("Fixture sudoku")
        result = require_status(player_api.get(public), 200).json()
        locked, maze = result["entries"][:2]
        assert locked["puzzle_type"] == "sudoku" and locked["preview"]["kind"] == "locked"
        assert locked["play_url"] is None and locked["progress"] is None
        assert maze["puzzle_type"] == "maze" and result["next_entry"]["puzzle_id"] == "maze"
        require_status(player_api.get("/api/puzzles/sudoku"), 423)
        assert require_status(player_api.get("/api/collections?q=mix&tag=weekend"), 200).json()["items"][0]["title"] == "Weekend mix"
        assert not player_api.get("/api/collections?tag=nonexistent").json()["items"]

        restricted = require_status(owner_api.post("/api/collections", data={
            "title": "Restricted mix", "viewers": ["Collections Player"],
        }), 201).json()
        private = "/api" + restricted["url"]
        require_status(owner_api.post(private + "/entries", data={"puzzle_id": "maze"}), 204)
        require_status(player_api.get(private), 200)
        require_status(outsider_api.get(private), 404)
        require_status(outsider_api.get(private + "/edit"), 404)
        assert "Restricted mix" not in player_api.get("/api/collections").text()
        shared = "/api/collections?scope=shared"
        assert [item["id"] for item in require_status(player_api.get(shared), 200).json()["items"]] == [restricted["id"]]
        assert not require_status(outsider_api.get(shared), 200).json()["items"]
        assert not require_status(owner_api.get(shared), 200).json()["items"]
        assert not require_status(player_api.get(shared + "&q=unrelated"), 200).json()["items"]
        player_web = browser.new_context(base_url=base)
        player_web.add_cookies([{"name": "session", "value": player_cookie, "url": base}])
        player_page = player_web.new_page()
        require_status(player_page.goto("/collections"), 200)
        player_page.get_by_role("link", name="Shared with me").click()
        expect(player_page.get_by_role("link", name="Restricted mix")).to_have_attribute("href", restricted["url"])
        require_status(player_api.put(private + "/bookmark"), 204)
        require_status(player_api.put(private + "/bookmark"), 204)
        assert player_api.get("/api/collections?scope=bookmarked").json()["items"][0]["id"] == restricted["id"]

        buffer = BytesIO()
        Image.new("RGB", (600, 300), "blue").save(buffer, "PNG")
        require_status(owner_api.put(private + "/cover", multipart={
            "image": {"name": "cover.png", "mimeType": "image/png", "buffer": buffer.getvalue()},
        }), 204)
        cover = restricted["url"] + "/cover"
        require_status(anonymous.get(cover), 404)
        require_status(outsider_api.get(cover), 404)
        image = require_status(player_api.get(cover), 200)
        assert image.headers["content-type"] == "image/webp"
        assert Image.open(BytesIO(image.body())).size == (480, 240)
        assert "no-store" in image.headers["cache-control"]

        require_status(owner_api.put(private, data={"title": "Restricted mix"}), 200)
        require_status(player_api.get(private), 404)
        require_status(player_api.get(cover), 404)
        assert not require_status(player_api.get(shared), 200).json()["items"]
        player_page.reload()
        expect(player_page.get_by_text("No collections found.")).to_be_visible()
        assert not player_api.get("/api/collections?scope=bookmarked").json()["items"]
        require_status(owner_api.put(private, data={"title": "Unlisted mix", "visibility": "unlisted"}), 200)
        require_status(outsider_api.get(private), 200)
        assert "Unlisted mix" not in outsider_api.get("/api/collections").text()
        require_status(player_api.delete(private + "/bookmark"), 204)

        with SessionLocal() as db:
            db.get(Puzzle, "hidden-later").puzzle_metadata = {"hidden": True}
            db.delete(db.get(Puzzle, "delete-later"))
            db.add_all([
                PuzzleAttempt(puzzle_id="prerequisite", user_id=player_id, answer="fixture", is_correct=True),
                PuzzleAttempt(puzzle_id="maze", user_id=player_id, answer="fixture", is_correct=True),
            ])
            db.commit()
        detail = require_status(player_api.get(public), 200).json()
        assert [entry["puzzle_id"] for entry in detail["entries"]] == ["sudoku", "maze"]
        assert detail["completed"] == 1 and detail["next_entry"]["puzzle_id"] == "sudoku"
        assert all(entry["progress"]["status"] == "not_started" for entry in outsider_api.get(public).json()["entries"]
                   if entry["progress"] is not None)
        assert owner_api.get(public + "/edit").json()["entries"][-1]["puzzle_id"] is None
        require_status(player_page.goto(public_path), 200)
        expect(player_page.get_by_text("1 of 2 completed")).to_be_visible()
        player_page.get_by_role("link", name="Continue", exact=True).click()
        expect(player_page.get_by_role("link", name="Back to Collection")).to_have_attribute("href", public_path)
        require_status(owner_api.delete(private), 204)
        require_status(owner_api.get(private), 404)
        require_status(owner_api.get("/api/puzzles/maze"), 200)
        browser.close()
finally:
    server.terminate()
    server.wait(timeout=15)

print("Collections web editing, API permissions, discovery, covers, mixed types, progress, and series gates passed.")
