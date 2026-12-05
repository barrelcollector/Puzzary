"""Exercise library thumbnails, saved-player board entries, and preview access."""
from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import sys
import time
from io import BytesIO

from qa_runtime import qa_directory

root = qa_directory("library-previews")
database = root / "library.sqlite"
database.unlink(missing_ok=True)
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]

base = f"http://127.0.0.1:{port}"
os.environ.update({
    "DATABASE_URL": os.getenv("PUZZARY_LIBRARY_TEST_DATABASE", f"sqlite:///{database.as_posix()}"), "APP_BASE_URL": base,
    "SESSION_SECRET": "isolated-library-preview-test", "UPLOAD_DIR": str(root / "uploads"),
})

from itsdangerous import TimestampSigner
from PIL import Image
from playwright.sync_api import Error, expect, sync_playwright

from app.database import SessionLocal
from app.main import SESSION_SECRET, hash_password, issue_api_token, puzzle_unlock_fingerprint
from app.models import AppSetting, Puzzle, PuzzleProgress, PuzzleSeries, PuzzleSeriesEntry, PuzzleThumbnail, User
from app.puzzles import get_puzzle_type
from app.schema_migrations import upgrade_database
from app.permissions import initialize_permissions


def picture(width, height, color):
    buffer = BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, "PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def session_cookie(user, unlocks=None):
    state = {"user_id": user.id, "session_version": 1}
    if unlocks:
        state["puzzle_unlocks"] = unlocks
    value = base64.b64encode(json.dumps(state).encode())
    return TimestampSigner(SESSION_SECRET).sign(value).decode()


def add_puzzle(db, puzzle_id, kind, *, play=None, solution=None, metadata=None, **fields):
    puzzle = Puzzle(
        id=puzzle_id, puzzle_type=kind, title=f"QA Card {puzzle_id}", theme="QA Library Previews",
        difficulty="easy", print_payload=play or {}, play_payload=play or {}, solution_payload=solution or {},
        puzzle_metadata=metadata or {}, **fields,
    )
    db.add(puzzle)
    return puzzle


upgrade_database()
for slug in ("jigsaw", "color", "sudoku", "crossword"):
    assert get_puzzle_type(slug), f"{slug} module is required"
portrait = picture(640, 960, "red")
landscape = picture(1000, 500, "blue")
jigsaw = {"image": portrait, "show_reference": True, "rows": 4, "columns": 4}
with SessionLocal() as db:
    owner = User(display_name="Preview owner", is_admin=True, is_active=True, session_version=1,
                 password_hash=hash_password("Library-preview-123"))
    player = User(display_name="Preview player", is_admin=False, is_active=True, session_version=1)
    db.add_all([owner, player, AppSetting(key="setup_status", value="complete")])
    db.commit()
    initialize_permissions(db)
    other_cookie = session_cookie(owner)
    player_cookie = session_cookie(player)
    token = issue_api_token(db, owner)
    player_token = issue_api_token(db, player)
    add_puzzle(db, "portrait", "jigsaw", play=jigsaw, metadata={"piece_count": 16, "manual_editor_options": {"image_data": portrait}})
    add_puzzle(db, "mystery", "jigsaw", play=jigsaw | {"show_reference": False})
    add_puzzle(db, "hidden-reference", "jigsaw", play=jigsaw, metadata={"show_reference": False})
    add_puzzle(db, "landscape", "color", play={"line_art": landscape}, metadata={"region_count": 40})
    add_puzzle(db, "progressive", "color", play={"line_art": landscape, "progressive": {"enabled": True}})
    add_puzzle(db, "missing", "color", play={"line_art": "data:image/png;base64,AAAA"})
    add_puzzle(db, "draft", "jigsaw", play=jigsaw, metadata={"draft": True})
    add_puzzle(db, "unlisted", "jigsaw", play=jigsaw, metadata={"visibility": "unlisted"})
    password = add_puzzle(db, "password", "jigsaw", play=jigsaw, access_password_hash=hash_password("Preview-pass-123"))
    unlocked_cookie = session_cookie(player, {"password": puzzle_unlock_fingerprint(password)})
    add_puzzle(db, "next-stage", "jigsaw", play=jigsaw)
    add_puzzle(db, "start-stage", "maze")
    sudoku = {"grid": [[1, 0], [0, 0]], "givens": {"0,0": 1}, "settings": {"grid_size": 2}}
    crossword = {"grid": [[{"open": True, "number": 1}, {"open": False, "letter": "X"}]]}
    add_puzzle(db, "sudoku", "sudoku", play=sudoku, solution={"grid": [[1, 2], [3, 4]], "givens": {"0,0": 1}})
    add_puzzle(db, "crossword", "crossword", play=crossword, solution={"grid": [["Z", "SECRET"]]})
    db.add(PuzzleSeries(id="preview-order", title="Preview order", require_previous=True, created_by_id=owner.id))
    db.flush()
    db.add_all([
        PuzzleSeriesEntry(series_id="preview-order", puzzle_id="start-stage", position=1),
        PuzzleSeriesEntry(series_id="preview-order", puzzle_id="next-stage", position=2),
        PuzzleProgress(puzzle_id="sudoku", user_id=player.id, progress_payload={"answers": {"1,0": "4"}}),
        PuzzleProgress(puzzle_id="crossword", user_id=player.id, progress_payload={"answers": {"0,0": "Q", "1,0": "X"}}),
    ])
    db.commit()

server = subprocess.Popen([
    sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--no-access-log",
])
try:
    with sync_playwright() as pw:
        anonymous = pw.request.new_context(base_url=base)
        api = pw.request.new_context(base_url=base, extra_http_headers={"Authorization": f"Bearer {token}"})
        player_api = pw.request.new_context(base_url=base, extra_http_headers={"Cookie": f"session={player_cookie}"})
        player_token_api = pw.request.new_context(base_url=base, extra_http_headers={"Authorization": f"Bearer {player_token}"})
        editor_api = pw.request.new_context(base_url=base, extra_http_headers={"Cookie": f"session={other_cookie}"})
        unlocked_api = pw.request.new_context(base_url=base, extra_http_headers={"Cookie": f"session={unlocked_cookie}"})
        for _ in range(120):
            try:
                if anonymous.get("/health").ok:
                    break
            except Error:
                pass
            time.sleep(0.1)
        else:
            raise AssertionError("Application failed to start")

        portrait_url = "/puzzles/portrait/thumbnail"
        assert anonymous.get(portrait_url).status == 404
        first = player_api.get(portrait_url)
        assert first.ok and first.headers["content-type"] == "image/webp", first.text() if not first.ok else first.headers
        assert first.headers["cache-control"] == "private, no-cache"
        assert api.get(portrait_url).ok
        assert player_api.get(portrait_url, headers={"If-None-Match": first.headers["etag"]}).status == 304
        assert anonymous.get(portrait_url, headers={"If-None-Match": first.headers["etag"]}).status == 404
        assert unlocked_api.get("/puzzles/password/thumbnail").ok
        for slug in ("mystery", "hidden-reference", "progressive", "missing", "draft", "unlisted", "password", "next-stage"):
            assert player_api.get(f"/puzzles/{slug}/thumbnail").status == 404, slug
        with Image.open(BytesIO(first.body())) as image:
            assert image.format == "WEBP" and image.size == (320, 480)
        with Image.open(BytesIO(player_api.get("/puzzles/landscape/thumbnail").body())) as image:
            assert image.size == (480, 240)

        result = player_api.get("/api/puzzles?q=QA+Card")
        assert result.ok, result.text()
        previews = {item["id"]: item["preview"] for item in result.json()["items"]}
        assert previews["portrait"]["image_url"] == portrait_url
        assert previews["portrait"]["rows"] == previews["portrait"]["columns"] == 4
        assert previews["portrait"]["meta"] == "4 × 4 · 16 pieces"
        assert "image" not in previews["portrait"]
        assert previews["mystery"]["image_url"] == previews["progressive"]["image_url"] == ""
        assert previews["password"]["kind"] == previews["next-stage"]["kind"] == "locked"

        browser = pw.chromium.launch()
        for width, cookie in ((360, player_cookie), (1366, player_cookie), (1366, other_cookie)):
            context = browser.new_context(base_url=base, viewport={"width": width, "height": 840})
            context.add_cookies([{"name": "session", "value": cookie, "url": base}])
            page = context.new_page()
            console_errors = []
            page.on("pageerror", lambda error: console_errors.append(str(error)))
            response = page.goto("/library?q=QA+Card&sort=title_asc")
            assert response.ok, response.status
            assert response.headers.get("cache-control") == "private, no-store", response.url
            assert "data:image/" not in page.content()
            assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            assert not console_errors, console_errors
            card = lambda name: page.locator(f'[data-library-puzzle="{name}"]')
            art = card("portrait").locator("img")
            art.scroll_into_view_if_needed()
            expect(art).to_have_class("library-thumbnail is-loaded")
            expect(art).to_have_attribute("loading", "lazy")
            assert art.evaluate("(image) => getComputedStyle(image).objectFit") == "contain"
            fallback = card("missing").locator("img")
            fallback.scroll_into_view_if_needed()
            expect(card("missing").get_by_text("Color", exact=True).first).to_be_visible()
            expect(fallback).to_have_class("library-thumbnail")
            expect(card("mystery").locator("img")).to_have_count(0)
            if cookie == player_cookie:
                expect(card("sudoku").locator(".player-entry")).to_have_text("4")
                expect(card("crossword").locator(".player-entry")).to_have_text("1Q")
                expect(card("sudoku").get_by_text("In progress")).to_be_visible()
                expect(card("password").locator("img")).to_have_count(0)
                expect(card("next-stage").locator("img")).to_have_count(0)
            else:
                expect(card("sudoku").locator(".player-entry")).to_have_count(0)
                expect(card("crossword").locator(".player-entry")).to_have_count(0)
            assert not console_errors, console_errors
            context.close()
        browser_editor = browser.new_context(base_url=base, viewport={"width": 390, "height": 844})
        browser_editor.add_cookies([{"name": "session", "value": other_cookie, "url": base}])
        editor = browser_editor.new_page()
        editor_path = "/admin/puzzles/start-stage/edit"
        assert editor.goto(editor_path).ok
        thumbnail_panel = editor.locator("#library-thumbnail")
        cover_file = {
            "name": "cover.png",
            "mimeType": "image/png",
            "buffer": base64.b64decode(landscape.split(",", 1)[1]),
        }
        image_input = thumbnail_panel.get_by_label("Thumbnail image")
        image_input.set_input_files({"name": "invalid.png", "mimeType": "image/png", "buffer": b"bad image"})
        thumbnail_panel.get_by_role("button", name="Set thumbnail").click()
        expect(thumbnail_panel.get_by_text("Choose a valid PNG, JPEG, or WebP image", exact=False)).to_be_visible()
        image_input.set_input_files(cover_file)
        thumbnail_panel.get_by_role("button", name="Set thumbnail").click()
        expect(thumbnail_panel.get_by_alt_text("Current custom thumbnail")).to_be_visible()
        manual_url = "/puzzles/start-stage/thumbnail"
        initial_cover = player_api.get(manual_url)
        assert initial_cover.ok
        assert anonymous.get(manual_url).status == 404
        assert player_api.get("/admin/puzzles/start-stage/thumbnail").status == 403
        with Image.open(BytesIO(initial_cover.body())) as image:
            assert image.format == "WEBP" and image.size == (480, 240)
        manual_card = player_api.get("/api/puzzles?q=start-stage").json()["items"][0]
        assert manual_card["preview"]["image_url"] == manual_url
        assert editor_api.post("/admin/puzzles/start-stage/thumbnail", form={"thumbnail_action": "remove"}).status == 403
        assert player_token_api.put("/api/puzzles/start-stage/thumbnail", multipart={"image": cover_file}).status == 403
        assert editor_api.put("/api/puzzles/start-stage/thumbnail", multipart={"image": cover_file}).status == 401

        image_input.set_input_files({
            "name": "new-cover.png", "mimeType": "image/png",
            "buffer": base64.b64decode(portrait.split(",", 1)[1]),
        })
        with editor.expect_response(lambda response: response.url.endswith("/start-stage/thumbnail") and response.request.method == "POST"):
            thumbnail_panel.get_by_role("button", name="Replace thumbnail").click()
        expect(editor.get_by_text("Thumbnail saved", exact=True)).to_be_visible()
        new_cover = player_api.get(manual_url, headers={"If-None-Match": initial_cover.headers["etag"]})
        assert new_cover.ok and new_cover.headers["etag"] != initial_cover.headers["etag"]
        with Image.open(BytesIO(new_cover.body())) as image:
            assert image.size == (320, 480)
        thumbnail_panel.get_by_role("button", name="Remove custom thumbnail").click()
        expect(thumbnail_panel.get_by_role("button", name="Set thumbnail")).to_be_visible()
        assert player_api.get(manual_url).ok  # Removing a Maze cover restores its board diagram.

        def write_cover(slug):
            result = api.put(f"/api/puzzles/{slug}/thumbnail", multipart={"image": cover_file})
            assert result.ok, result.text()
            return result.json()["thumbnail_url"]

        cover_path = write_cover("portrait")
        assert player_api.get(cover_path).headers["etag"] != first.headers["etag"]
        assert api.delete("/api/puzzles/portrait/thumbnail").status == 204
        assert player_api.get(cover_path).headers["etag"] == first.headers["etag"]
        for slug in ("mystery", "progressive", "draft", "password", "next-stage"):
            cover_path = write_cover(slug)
            assert editor_api.get(f"/admin/puzzles/{slug}/thumbnail").ok
            assert player_api.get(cover_path).status == 404, slug
            if slug == "password":
                assert unlocked_api.get(cover_path).ok
        with SessionLocal() as db:
            db.delete(db.get(Puzzle, "draft"))
            db.commit()
            assert db.get(PuzzleThumbnail, "draft") is None
        browser_editor.close()
        browser.close()

        with SessionLocal() as db:
            puzzle = db.get(Puzzle, "portrait")
            puzzle.play_payload = jigsaw | {"image": picture(640, 960, "green")}
            db.commit()
        changed = player_api.get(portrait_url, headers={"If-None-Match": first.headers["etag"]})
        assert changed.ok and changed.headers["etag"] != first.headers["etag"]
        with SessionLocal() as db:
            puzzle = db.get(Puzzle, "portrait")
            puzzle.play_payload = jigsaw | {"show_reference": False}
            db.commit()
        assert player_api.get(portrait_url, headers={"If-None-Match": changed.headers["etag"]}).status == 404
finally:
    server.terminate()
    server.wait(timeout=15)

print("PASS: Library previews, private player entries, cache and access, and custom thumbnail upload, replace, and remove")
