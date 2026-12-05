"""Verify shared history, scoped undo/redo, and reconnects on an isolated server."""

import base64
import json
import os
import socket
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

import requests
import uvicorn
from itsdangerous import TimestampSigner
from playwright.sync_api import sync_playwright
from sqlalchemy import func, inspect, select

from qa_runtime import qa_directory


with TemporaryDirectory(dir=qa_directory("group-action-history"), ignore_cleanup_errors=True) as directory:
    os.environ["DATABASE_URL"] = os.environ.get("PUZZARY_HISTORY_TEST_DB") or (
        "sqlite:///" + directory.replace("\\", "/") + "/group-history.sqlite"
    )
    os.environ["SESSION_SECRET"] = "isolated-group-history-tests"
    os.environ["UPLOAD_DIR"] = directory

    from app.database import SessionLocal, engine
    from app.group_history import HISTORY_LIMIT
    from app.main import app, hash_secret
    from app.models import GroupAction, GroupSolve, Puzzle, User
    from app.puzzles import get_puzzle_type
    from app.schema_migrations import upgrade_database

    assert not inspect(engine).get_table_names(), "Use an empty, disposable test database."
    upgrade_database()
    generated = get_puzzle_type("takuzu").manual_builder({
        "solution_grid": [[0, 0, 1, 1], [0, 1, 0, 1], [1, 0, 1, 0], [1, 1, 0, 0]],
        "given_count": 0, "seed": "group-undo",
    })
    with SessionLocal() as db:
        users = [
            User(display_name="History host", is_admin=True, api_token_hash=hash_secret("history-qa-token")),
            User(display_name="History player", is_admin=True),
            User(display_name="History spectator"),
            User(display_name="History outsider"),
        ]
        puzzle = Puzzle(
            id="history-qa", puzzle_type="takuzu", title="History test", theme="test", difficulty="easy",
            play_payload=generated.play_payload, print_payload=generated.print_payload,
            solution_payload=generated.solution_payload, puzzle_metadata={},
        )
        db.add_all([puzzle, *users])
        db.commit()
        user_ids = [user.id for user in users]
    solution = {
        f"{x},{y}": str(value) for y, row in enumerate(generated.solution_payload["grid"])
        for x, value in enumerate(row) if f"{x},{y}" not in generated.solution_payload["givens"]
    }
    first, second = list(solution)[:2]
    wrong = str(1 - int(solution[first]))

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{listener.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error"))
    thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()

    def signed_session(user_id):
        data = base64.b64encode(json.dumps({"user_id": user_id, "session_version": 1}).encode())
        return TimestampSigner(os.environ["SESSION_SECRET"]).sign(data).decode()

    def call(client, path, body=None, expected=200):
        response = client.get(base + path) if body is None else client.post(base + path, data=body)
        assert response.status == expected, (path, response.status, response.text()[:1000])
        return response.json()

    def payload(state, kind, changes=None, target_revision=None):
        return {
            "action_id": str(uuid.uuid4()), "revision": state["revision"], "puzzle_id": state["puzzle_id"],
            "kind": kind, "changes": changes or {}, "target_revision": target_revision,
        }

    def history(state, revision):
        return next(item for item in state["history"] if item["revision"] == revision)

    try:
        deadline = monotonic() + 10
        while not server.started and monotonic() < deadline:
            sleep(0.02)
        assert server.started
        with sync_playwright() as playwright:
            chromium = playwright.chromium.launch()
            contexts = [chromium.new_context(viewport={"width": 390, "height": 844}) for _ in user_ids]
            for context, user_id in zip(contexts, user_ids):
                context.add_cookies([{"name": "session", "value": signed_session(user_id), "url": base}])
            host, player, spectator, outsider = [context.request for context in contexts]
            group = call(host, "/api/puzzles/history-qa/groups", {})
            path = "/api/groups/" + group["id"]
            call(player, "/api/groups/join", {"code": group["code"]})
            call(spectator, "/api/groups/join", {"code": group["code"], "spectator": True})
            call(outsider, path, expected=403)
            assert not group["moderator_undo"]

            # Open a watching browser before the edits to verify live activity updates.
            page = contexts[0].new_page()
            page.set_default_timeout(8000)
            page.goto(base + group["url"])
            page.get_by_text("Activity history", exact=True).click()

            move = payload(group, "patch", {first: wrong}) | {"target": "PRIVATE-HISTORY-TARGET"}
            group = call(host, path + "/actions", move)
            first_rev = group["revision"]
            assert "PRIVATE-HISTORY-TARGET" not in json.dumps(group["history"])
            assert "PRIVATE-HISTORY-TARGET" not in json.dumps(group["recent"])
            group = call(player, path + "/actions", payload(group, "patch", {second: solution[second]}))
            second_rev = group["revision"]
            assert history(group, first_rev)["unavailable"]
            call(player, path + "/actions", payload(group, "undo", target_revision=first_rev), expected=403)
            call(spectator, path + "/actions", payload(group, "undo", target_revision=first_rev), expected=403)

            first_row = page.locator(f'[data-history-revision="{first_rev}"]')
            second_row = page.locator(f'[data-history-revision="{second_rev}"]')
            assert first_row.get_by_role("button", name="Undo", exact=False).is_enabled(timeout=8000)
            second_row.get_by_text("Only the player", exact=False).wait_for()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_label("Player", exact=True).select_option(str(user_ids[0]))
            assert first_row.is_visible() and not second_row.is_visible()
            page.get_by_label("Player", exact=True).select_option("")
            first_row.get_by_role("button", name="Undo", exact=False).click()
            page.get_by_text("Undo applied to the shared puzzle.").wait_for()
            group = call(player, path)
            undo_rev = group["revision"]
            assert group["state"]["answers"] == {second: solution[second]}
            assert set(group["state"]["_attribution"]["owners"]) == {second}
            assert history(group, undo_rev)["reverts_revision"] == first_rev
            assert history(group, first_rev)["unavailable"] == "This action has already been reversed."

            # Reconnect in a new tab and repeat an accepted correction safely.
            page.reload()
            page.get_by_text("Activity history", exact=True).click()
            assert page.locator(f'[data-history-revision="{undo_rev}"]').get_by_role("button", name="Redo", exact=False).is_enabled(timeout=8000)
            redo_requests = [payload(group, "redo", target_revision=undo_rev) for _ in range(2)]
            with ThreadPoolExecutor(max_workers=2) as workers:
                responses = list(workers.map(lambda data: requests.post(
                    base + path + "/actions", json=data, timeout=10,
                    headers={"Authorization": "Bearer history-qa-token"},
                ), redo_requests))
            assert sorted(response.status_code for response in responses) == [200, 409]
            accepted = next(index for index, response in enumerate(responses) if response.status_code == 200)
            group = responses[accepted].json()
            redo_rev = group["revision"]
            assert call(host, path + "/actions", redo_requests[accepted])["revision"] == redo_rev
            assert group["state"]["_attribution"]["owners"][first]["user_id"] == user_ids[0]
            assert group["state"]["_attribution"]["owners"][second]["user_id"] == user_ids[1]

            group = call(player, path + "/actions", payload(group, "patch", {first: solution[first]}))
            previous = group["revision"]
            group = call(host, path + "/settings", {"moderator_undo": True})
            assert history(group, redo_rev)["unavailable"] == "A later move changed part of this edit."
            call(host, path + "/actions", payload(group, "undo", target_revision=redo_rev), expected=409)
            group = call(host, path + "/actions", payload(group, "undo", target_revision=previous))
            assert group["state"]["answers"][first] == wrong
            assert group["state"]["_attribution"]["owners"][first]["user_id"] == user_ids[0]
            group = call(host, path + "/host", {"user_id": user_ids[1]})
            assert group["host_id"] == user_ids[1] and group["moderator_undo"]
            assert history(call(player, path), second_rev)["unavailable"] == ""

            group = call(player, path + "/actions", payload(group, "patch", solution))
            complete = group["revision"]
            assert group["completed"] and history(group, complete)["completion_change"] == "completed"
            group = call(player, path + "/actions", payload(group, "undo", target_revision=complete))
            assert not group["completed"]
            assert history(group, group["revision"])["completion_change"] == "reopened"
            assert history(group, complete)["completion_change"] == "completed"
            group = call(player, path + "/actions", payload(group, "check"))
            checked = group["revision"]
            assert history(group, checked)["unavailable"] == "This action cannot be reversed."
            call(player, path + "/actions", payload(group, "undo", target_revision=checked), expected=409)
            assert history(group, checked - 1)["unavailable"].startswith("A later action")

            page.close()
            with SessionLocal() as db:
                row = db.get(GroupSolve, group["id"])
                for revision in range(row.revision + 1, row.revision + HISTORY_LIMIT + 3):
                    db.add(GroupAction(
                        group_id=row.id, action_id=str(uuid.uuid4()), user_id=user_ids[1],
                        revision=revision, kind="check", created_at=datetime.now(timezone.utc),
                    ))
                row.revision = revision
                db.commit()
            group = call(player, path)
            assert len(group["history"]) == HISTORY_LIMIT
            trimmed = call(player, path + "/actions", payload(group, "check"))
            assert len(trimmed["history"]) == HISTORY_LIMIT
            with SessionLocal() as db:
                assert db.scalar(select(func.count()).select_from(GroupAction)
                                 .where(GroupAction.group_id == group["id"])) == HISTORY_LIMIT
            call(host, path + "/actions", move, expected=409)
            chromium.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        engine.dispose()

print("Shared history, filters, synchronized undo/redo, attribution, completion, moderation, replay, and retention passed.")
