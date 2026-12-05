"""Exercise revision history, authorization, and player isolation on an isolated database."""

import base64
from datetime import datetime, timedelta, timezone
import json
import os
import socket
from threading import Thread
from time import monotonic, sleep
from tempfile import TemporaryDirectory

from requests import Session
import uvicorn
from itsdangerous import TimestampSigner
from playwright.sync_api import sync_playwright
from sqlalchemy import inspect, select

from qa_runtime import qa_directory


class Client(Session):
    def __init__(self, base, headers=None):
        super().__init__()
        self.base = base
        if headers:
            self.headers.update(headers)

    def request(self, method, url, **kwargs):
        kwargs["allow_redirects"] = False
        kwargs.setdefault("timeout", 10)
        return super().request(method, self.base + url, **kwargs)


with TemporaryDirectory(dir=qa_directory("puzzle-revisions"), ignore_cleanup_errors=True) as directory:
    os.environ["DATABASE_URL"] = os.environ.get("PUZZARY_REVISION_TEST_DB") or (
        "sqlite:///" + directory.replace("\\", "/") + "/revisions.sqlite"
    )
    os.environ["SESSION_SECRET"] = "isolated-puzzle-revision-tests"
    os.environ["UPLOAD_DIR"] = directory

    from app.database import SessionLocal, engine
    from app.main import app, hash_secret, offline_puzzle_version, puzzle_progress_complete
    from app.models import (
        GroupSolve, Puzzle, PuzzleAttempt, PuzzleProgress, PuzzleRevision, PuzzleRevisionProgress, User,
    )
    from app.puzzles import get_puzzle_type

    assert not inspect(engine).get_table_names(), "Use an empty, disposable database."
    from app.schema_migrations import upgrade_database
    upgrade_database()
    plugin = get_puzzle_type("takuzu")
    generated = plugin.manual_builder({
        "solution_grid": [[0, 0, 1, 1], [0, 1, 0, 1], [1, 0, 1, 0], [1, 1, 0, 0]],
        "given_count": 0, "seed": "puzzle-revisions",
    })
    values = {
        "puzzle_type": "takuzu", "title": "Revision original", "theme": "test", "difficulty": "easy",
        "prompt": generated.prompt, "print_payload": generated.print_payload,
        "play_payload": generated.play_payload,
        "solution_payload": generated.solution_payload | {"kind": "takuzu", "private_marker": "never-render-qa-answer"},
        "metadata": {"private_marker": "never-render-qa-metadata"},
        "hints": ["First hint"], "draft": False,
    }
    with SessionLocal() as db:
        editor = User(display_name="Revision Editor", is_admin=True, api_token_hash=hash_secret("editor-token"))
        player = User(display_name="Revision Player")
        db.add_all([editor, player])
        db.commit()
        editor_id, player_id = editor.id, player.id

    def sign_in(client, user_id):
        session = base64.b64encode(json.dumps({"user_id": user_id, "session_version": 1}).encode())
        token = TimestampSigner(os.environ["SESSION_SECRET"]).sign(session).decode()
        client.cookies.set("session", token, domain="127.0.0.1", path="/")

    def status(response, expected=200):
        assert response.status_code == expected, (response.url, response.status_code, response.text[:1000])
        return response

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{listener.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error"))
    thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = monotonic() + 10
        while not server.started and monotonic() < deadline:
            sleep(0.02)
        assert server.started

        admin = Client(base, headers={"Authorization": "Bearer editor-token"})
        browser = Client(base)
        player = Client(base)
        sign_in(browser, editor_id)
        sign_in(player, player_id)
        created = status(admin.post("/api/puzzles/manual", json=values)).json()
        puzzle_id = created["id"]
        api = f"/api/puzzles/{puzzle_id}"
        history = f"/api/admin/puzzles/{puzzle_id}/revisions"
        web_history = f"/admin/puzzles/{puzzle_id}/revisions"
        assert created["puzzle_revision"] == 1 and created["play_version"] == 1
        status(player.get(history), 403)
        assert Client(base).get(history).status_code == 401
        initial = status(admin.get(history)).json()["revisions"][0]
        assert initial["editor"] == "Revision Editor" and initial["state"] == "published"
        page = status(browser.get(web_history + "/1"))
        assert "Revision 1 preview" in page.text and "data:image/webp;base64," in page.text
        assert "never-render-qa" not in page.text and "no-store" in page.headers["Cache-Control"]
        assert "never-render-qa" not in status(admin.get(history + "/1")).text

        status(player.post(api + "/progress", json={"answers": {"1,0": "0"}}))
        with SessionLocal() as db:
            db.add(PuzzleAttempt(puzzle_id=puzzle_id, user_id=player_id, answer="old solve", is_correct=True,
                                 revision_number=1, play_version=1))
            db.commit()

        values = values | {"title": "Revision renamed"}
        edited = status(admin.patch(api + "/manual", json=values, headers={"X-Puzzary-Change-Note": "Rename"})).json()
        assert edited["puzzle_revision"] == 2 and edited["play_version"] == 1
        same = status(admin.patch(api + "/manual", json=values)).json()
        assert same["puzzle_revision"] == 2
        assert status(player.get(api + "/progress")).json()["answers"] == {"1,0": "0"}
        status(player.post(api + "/progress", json={"answers": {"1,0": "0"}}, headers={
            "X-Puzzary-Play-Version": "1", "X-Puzzary-Puzzle-Revision": "1",
        }))
        compared = status(admin.get(history + "/2?compare=1")).json()
        assert compared["note"] == "Rename" and compared["changes"] == [
            {"label": "Title", "before": "Revision original", "after": "Revision renamed"},
        ]

        group = status(admin.post(api + "/groups", json={})).json()
        assert group["puzzle_revision"] == 2
        changed = values | {"solution_payload": values["solution_payload"] | {"private_marker": "new-private-answer"}}
        status(admin.patch(api + "/manual", json=changed), 409)
        assert status(admin.get(history)).json()["revisions"][0]["number"] == 2
        with SessionLocal() as db:
            assert db.get(Puzzle, puzzle_id).solution_payload["private_marker"] == "never-render-qa-answer"
            old_offline_version = offline_puzzle_version(db.get(Puzzle, puzzle_id))
            db.get(GroupSolve, group["id"]).closed = True
            db.commit()

        changed_result = status(admin.patch(api + "/manual", json=changed)).json()
        assert changed_result["puzzle_revision"] == 3 and changed_result["play_version"] == 2
        status(admin.get("/api/groups/" + group["id"]), 410)
        status(player.post(api + "/progress", json={"answers": {"1,0": "0"}}, headers={"X-Puzzary-Play-Version": "1"}), 409)
        status(player.post(api + "/reset"), 409)
        assert status(player.get(api + "/progress")).json()["answers"] == {}
        with SessionLocal() as db:
            assert offline_puzzle_version(db.get(Puzzle, puzzle_id)) != old_offline_version
            archived = db.scalar(select(PuzzleRevisionProgress).where(PuzzleRevisionProgress.puzzle_id == puzzle_id))
            assert archived.revision_number == 1 and archived.progress_payload["answers"] == {"1,0": "0"}
            assert db.scalar(select(PuzzleAttempt).where(PuzzleAttempt.puzzle_id == puzzle_id)).answer == "old solve"
            assert not puzzle_progress_complete(db, db.get(Puzzle, puzzle_id), db.get(User, player_id))

        status(player.post(api + "/progress", json={"answers": {"1,0": "1"}}, headers={"X-Puzzary-Play-Version": "2"}))
        with SessionLocal() as db:
            progress = db.scalar(select(PuzzleProgress).where(PuzzleProgress.puzzle_id == puzzle_id))
            assert progress.revision_number == 3

        status(admin.post(history + "/1/restore", json={"expected_head": 2}), 409)
        status(browser.post(web_history + "/1/restore", data={"expected_head": 3}), 403)
        scheduled_at = datetime.now(timezone.utc) + timedelta(days=5)
        with SessionLocal() as db:
            puzzle = db.get(Puzzle, puzzle_id)
            puzzle.publish_at = scheduled_at
            puzzle.puzzle_metadata = puzzle.puzzle_metadata | {"visibility": "unlisted", "offline_disabled": True}
            db.commit()
        status(player.get(api + "/progress"), 403)
        restored = status(admin.post(history + "/1/restore", json={"expected_head": 4, "change_note": "Rollback"})).json()
        assert restored == {"revision": 5, "restored_from": 1}
        newest = status(admin.get(history)).json()["revisions"][0]
        assert newest["state"] == "scheduled" and newest["restored_from"] == 1 and newest["note"] == "Rollback"
        with SessionLocal() as db:
            puzzle = db.get(Puzzle, puzzle_id)
            assert puzzle.title == "Revision original" and puzzle.play_version == 3
            assert puzzle.publish_at.replace(tzinfo=timezone.utc) == scheduled_at
            assert puzzle.puzzle_metadata["visibility"] == "unlisted" and puzzle.puzzle_metadata["offline_disabled"]
        status(player.get(api + "/progress"), 403)

        with sync_playwright() as playwright:
            chromium = playwright.chromium.launch()
            context = chromium.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            context.add_cookies([{"name": "session", "value": browser.cookies.get("session"), "url": base}])
            page = context.new_page()
            page.goto(base + web_history + "/2")
            assert page.get_by_role("heading", name="Revision 2 preview").is_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_label("Change note").fill("Restore from browser")
            page.get_by_label("Apply this version to the current puzzle").check()
            page.get_by_role("button", name="Restore revision 2").click()
            page.wait_for_url(base + web_history + "/6")
            assert page.get_by_role("heading", name="Revision 6 preview").is_visible()
            chromium.close()
        with SessionLocal() as db:
            puzzle = db.get(Puzzle, puzzle_id)
            assert puzzle.title == "Revision renamed" and puzzle.play_version == 3
            assert db.get(PuzzleRevision, (puzzle_id, 6)).restored_from == 2
            db.delete(puzzle)
            db.commit()
            assert db.get(PuzzleRevision, (puzzle_id, 1)) is None
            assert db.scalar(select(PuzzleRevisionProgress).where(PuzzleRevisionProgress.puzzle_id == puzzle_id)) is None
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        engine.dispose()

print("Revision API and web preview, privacy, compatible edits, attempt history, stale saves, Group Solve, and scheduled restore passed.")
