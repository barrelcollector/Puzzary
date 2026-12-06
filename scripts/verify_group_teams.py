"""Exercise team management and synchronization on an isolated server."""

import base64
import json
import os
import socket
import uuid
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

import uvicorn
from itsdangerous import TimestampSigner
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import inspect

from qa_runtime import qa_directory


with TemporaryDirectory(dir=qa_directory("group-teams"), ignore_cleanup_errors=True) as directory:
    os.environ["DATABASE_URL"] = os.environ.get("PUZZARY_TEAMS_TEST_DB") or (
        "sqlite:///" + directory.replace("\\", "/") + "/group-teams.sqlite"
    )
    os.environ["SESSION_SECRET"] = "isolated-group-history-tests"
    os.environ["UPLOAD_DIR"] = directory

    from dataclasses import replace
    from unittest.mock import patch

    from app.database import SessionLocal, engine
    from app.main import app
    from app.models import Puzzle, User
    from app.puzzles import get_puzzle_type
    from app.schema_migrations import upgrade_database

    assert not inspect(engine).get_table_names(), "Use an empty, disposable test database."
    upgrade_database()
    module = get_puzzle_type("takuzu")
    generated = module.manual_builder({
        "solution_grid": [[0, 0, 1, 1], [0, 1, 0, 1], [1, 0, 1, 0], [1, 1, 0, 0]],
        "given_count": 0, "seed": "group-undo",
    })
    with SessionLocal() as db:
        users = [
            User(display_name="Team host", is_admin=True),
            User(display_name="Team player"),
            User(display_name="Team spectator", is_admin=True),
            User(display_name="Late player"),
        ]
        puzzle = Puzzle(
            id="teams-qa", puzzle_type="takuzu", title="Teams test", theme="test", difficulty="easy",
            play_payload=generated.play_payload, print_payload=generated.print_payload,
            solution_payload=generated.solution_payload, puzzle_metadata={},
        )
        maze = get_puzzle_type("maze").generator("General", "easy", None, "teams-maze", None)
        db.add_all([puzzle, Puzzle(
            id="teams-maze", puzzle_type="maze", title="Team maze", theme="test", difficulty="easy",
            print_payload=maze.print_payload, play_payload=maze.play_payload, solution_payload=maze.solution_payload,
        ), *users])
        db.commit()
        user_ids = [user.id for user in users]
    solution = {
        f"{x},{y}": str(value) for y, row in enumerate(generated.solution_payload["grid"])
        for x, value in enumerate(row) if f"{x},{y}" not in generated.solution_payload["givens"]
    }
    first = next(iter(solution))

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


    try:
        deadline = monotonic() + 10
        while not server.started and monotonic() < deadline:
            sleep(0.02)
        assert server.started
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            contexts = [browser.new_context(viewport={"width": 390, "height": 844}) for _ in user_ids]
            for context, user_id in zip(contexts, user_ids):
                context.add_cookies([{"name": "session", "value": signed_session(user_id), "url": base}])
            host, player, spectator, late = [context.request for context in contexts]
            group = call(host, "/api/puzzles/teams-qa/groups", {"public_lobby": True, "allow_spectators": True})
            path = "/api/groups/" + group["id"]
            endpoint = path + "/teams"
            assert group["teams"] == [] and group["context"]["participants"] == [user_ids[0]]
            assert call(player, "/api/groups/join", {"code": group["code"]})["teams"] == []
            call(spectator, "/api/groups/join", {"code": group["code"], "spectator": True})

            host_page, viewer_page = [context.new_page() for context in contexts[:2]]
            for page in (host_page, viewer_page):
                page.set_default_timeout(8000)
                page.goto(base + group["url"])
                expect(page.locator("#group-solve")).to_have_attribute("data-revision", "0")
            host_page.get_by_text("Teams", exact=True).click()
            host_page.get_by_label("New team name").fill("Amber")
            host_page.locator("[data-team-action=create]").get_by_label("Team color").fill("#CC8800")
            host_page.get_by_role("button", name="Create team").click()
            expect(host_page.locator("#group-team-summary")).to_contain_text("Amber")
            amber = call(host, path)["teams"][0]["id"]
            blue = call(host, endpoint, {"action": "create", "name": "Blue", "capacity": 1})["teams"][1]["id"]
            assert call(host, endpoint, {"action": "update", "team_id": amber, "name": "Ember"})["teams"][0]["id"] == amber
            call(player, endpoint, {"action": "balance"}, expected=403)
            call(spectator, endpoint, {"action": "remove", "team_id": amber}, expected=403)
            call(host, endpoint, {"action": "assign", "participant_id": user_ids[2], "team_id": amber}, expected=404)

            host_page.get_by_label("Player to assign").select_option(str(user_ids[1]))
            host_page.get_by_label("Destination team").select_option(blue)
            host_page.get_by_role("button", name="Assign player").click()
            viewer_label = viewer_page.locator(f'[data-player="{user_ids[1]}"] .group-team-name')
            expect(viewer_label).to_have_text("Blue")
            call(host, endpoint, {"action": "assign", "participant_id": user_ids[0], "team_id": blue}, expected=409)
            state = call(host, path)
            seen = []
            def observe(state, action, solution):
                seen.append(action["team_by_participant"])
                return module.collaboration(state, action, solution)

            observer = replace(module, collaboration=observe)
            with patch("app.groups.get_puzzle_type", side_effect=lambda kind: observer if kind == "takuzu" else get_puzzle_type(kind)):
                patched = call(host, path + "/actions", {
                    "kind": "patch", "action_id": str(uuid.uuid4()), "puzzle_id": state["puzzle_id"],
                    "revision": state["revision"], "changes": {first: solution[first]},
                })
            assert seen == [{user_ids[1]: blue}]
            call(late, "/api/groups/join", {"code": group["code"]})
            assert call(late, path)["context"]["team_by_participant"].get(str(user_ids[3])) is None

            balanced = call(host, endpoint, {"action": "balance"})
            assert [len(team["participant_ids"]) for team in balanced["teams"]] == [2, 1]
            assert balanced["state"] == patched["state"] and balanced["puzzle_epoch"] == patched["puzzle_epoch"]
            assert balanced["context"]["team_by_participant"][str(user_ids[1])] == blue
            lobby = call(late, "/api/groups/lobby")
            assert next(item for item in lobby["groups"] if item["id"] == group["id"])["team_count"] == 2
            assert "Ember" not in json.dumps(lobby)

            viewer_page.reload()
            expect(viewer_page.locator("#group-team-manager")).to_be_hidden()
            expect(viewer_label).to_have_text("Blue")
            promoted = call(host, path + "/host", {"user_id": user_ids[1]})
            assert promoted["host_id"] == user_ids[1] and promoted["teams"] == balanced["teams"]
            assert call(player, endpoint, {"action": "remove", "team_id": blue})["teams"] == balanced["teams"][:1]
            expect(viewer_label).to_have_text("Unassigned")
            expect(viewer_page.locator("#group-teams")).to_be_visible()
            assert viewer_page.evaluate("document.documentElement.scrollWidth <= innerWidth")

            # A departed player frees a slot and returns unassigned.
            call(late, path + "/leave", {})
            assert call(player, path)["teams"][0]["participant_ids"] == [user_ids[0]]
            call(late, "/api/groups/join", {"code": group["code"]})
            assert str(user_ids[3]) not in call(late, path)["context"]["team_by_participant"]
            state = call(player, path)
            moved = call(player, path + "/puzzle", {"puzzle_id": "teams-maze", "revision": state["revision"]})
            assert moved["teams"] == state["teams"]
            returned = call(player, path + "/puzzle", {"puzzle_id": "teams-qa", "revision": moved["revision"]})
            assert returned["teams"] == moved["teams"] and returned["state"] == patched["state"]
            final = call(player, endpoint, {"action": "remove", "team_id": amber})
            assert final["teams"] == [] and final["state"] == patched["state"]
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        engine.dispose()

print("Team editing, capacity, balanced assignment, privacy, live roster, reconnect, host transfer, and shared progress passed.")
