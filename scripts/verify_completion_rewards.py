"""Exercise reward eligibility, earning, and presentation on an isolated server."""

import base64
import json
import os
import socket
from datetime import datetime, timedelta, timezone
from io import BytesIO
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

import uvicorn
from PIL import Image
from itsdangerous import TimestampSigner
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import inspect

from qa_runtime import qa_directory


with TemporaryDirectory(dir=qa_directory("completion-rewards"), ignore_cleanup_errors=True) as directory:
    os.environ["DATABASE_URL"] = os.environ.get("PUZZARY_REWARDS_TEST_DB") or (
        "sqlite:///" + directory.replace("\\", "/") + "/completion-rewards.sqlite"
    )
    os.environ["SESSION_SECRET"] = "isolated-group-history-tests"
    os.environ["UPLOAD_DIR"] = directory


    from app.database import SessionLocal, engine
    from app.main import app
    from app.models import Puzzle, PuzzleCollection, PuzzleCollectionEntry, PuzzleSeries, PuzzleSeriesEntry, User
    from app.puzzles import get_puzzle_type
    from app.schema_migrations import upgrade_database

    assert not inspect(engine).get_table_names(), "Use an empty, disposable test database."
    upgrade_database()
    generated = get_puzzle_type("takuzu").manual_builder({
        "solution_grid": [[0, 0, 1, 1], [0, 1, 0, 1], [1, 0, 1, 0], [1, 1, 0, 0]],
        "given_count": 0, "seed": "reward-qa",
    })
    answers = {f"{x},{y}": str(v) for y, row in enumerate(generated.solution_payload["grid"])
               for x, v in enumerate(row) if f"{x},{y}" not in generated.solution_payload["givens"]}

    with SessionLocal() as db:
        owner, player, other = User(display_name="Reward owner", is_admin=True), User(display_name="Earner"), User(display_name="Other player")
        db.add_all([owner, player, other])
        db.flush()
        identities = (owner.id, player.id, other.id)
        for slug in ("one", "two", "added", "scheduled", "hidden"):
            db.add(Puzzle(
                id=slug, puzzle_type="takuzu", title=f"Reward puzzle {slug}", theme="test", difficulty="easy",
                created_by_id=owner.id, play_payload=generated.play_payload, print_payload=generated.print_payload,
                solution_payload=generated.solution_payload,
                publish_at=datetime.now(timezone.utc) + timedelta(days=1) if slug == "scheduled" else None,
                puzzle_metadata={"visibility": "unlisted"} if slug == "hidden" else {},
            ))
        series = PuzzleSeries(id="sequence", title="Sequence", created_by_id=owner.id)
        collection = PuzzleCollection(id="portfolio", title="Portfolio", created_by_id=owner.id,
                                      visibility="restricted", viewers=[player])
        db.add_all([series, collection])
        db.flush()
        for index, slug in enumerate(("one", "two", "scheduled"), 1):
            db.add(PuzzleSeriesEntry(series_id=series.id, puzzle_id=slug, position=index))
        for index, slug in enumerate(("one", "two", "hidden"), 1):
            db.add(PuzzleCollectionEntry(collection_id=collection.id, puzzle_id=slug, position=index))
        db.commit()

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{listener.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error"))
    thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)

    def signed_session(user_id):
        data = base64.b64encode(json.dumps({"user_id": user_id, "session_version": 1}).encode())
        return TimestampSigner(os.environ["SESSION_SECRET"]).sign(data).decode()

    def status(response, expected=200):
        assert response.status == expected, (response.url, response.status, response.text()[:700])
        return response

    image_bytes = BytesIO()
    Image.new("RGB", (900, 400), "navy").save(image_bytes, "PNG")
    upload = {"name": "reward.png", "mimeType": "image/png", "buffer": image_bytes.getvalue()}
    thread.start()
    try:
        deadline = monotonic() + 10
        while not server.started and monotonic() < deadline:
            sleep(0.02)
        assert server.started
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            contexts = [browser.new_context(base_url=base, viewport={"width": 390, "height": 844}) for _ in identities]
            for context, user_id in zip(contexts, identities):
                context.add_cookies([{"name": "session", "value": signed_session(user_id), "url": base}])
            admin, player, outsider = [context.request for context in contexts]
            editor = contexts[0].new_page()
            scope_paths = {scope: f"/admin/rewards/{scope}/{identity}" for scope, identity in (
                ("puzzle", "two"), ("series", "sequence"), ("collection", "portfolio"),
            )}
            for scope, path in scope_paths.items():
                status(editor.goto(path))
                form = {"csrf": editor.locator("input[name=csrf]").first.input_value()}
                if scope != "series":
                    form["message"] = "<b>Earned " + scope + "</b>"
                if scope != "collection":
                    form.update({"image": upload, "alt_text": "Blue landscape"})
                status(admin.post(path, multipart=form, max_redirects=0), 303)
                editor.reload()
                expect(editor.get_by_role("heading", name="Saved preview")).to_be_visible()
            status(outsider.get(scope_paths["puzzle"]), 403)
            status(outsider.get(scope_paths["puzzle"] + "/image"), 403)
            status(admin.post(scope_paths["puzzle"], form={"message": "Missing CSRF"}), 403)
            status(admin.post(scope_paths["collection"], multipart={
                "csrf": editor.locator("input[name=csrf]").first.input_value(),
                "image": {"name": "fake.svg", "mimeType": "image/svg+xml", "buffer": b"<svg/>"},
                "alt_text": "Bad",
            }), 422)
            assert status(player.get("/api/rewards")).json()["rewards"] == []
            status(player.post("/api/puzzles/one/progress", data={"answers": answers}))
            with SessionLocal() as db:
                db.add(PuzzleCollectionEntry(collection_id="portfolio", puzzle_id="added", position=4))
                db.commit()
            assert status(player.get("/api/rewards")).json()["rewards"] == []

            page = contexts[1].new_page()
            status(page.goto("/puzzles/two"))
            result = page.evaluate("""async answers => {
              const packageResponse = await fetch('/api/puzzles/two/offline-package');
              const pack = await packageResponse.json();
              const response = await fetch('/api/puzzles/two/offline-sync', {
                method: 'POST', headers: {'Content-Type':'application/json'},
                body: JSON.stringify({base_revision:pack.progress.revision, puzzle_version:pack.puzzle_version, progress:{answers}})
              });
              return [response.status, response.headers.get('X-Puzzary-Rewards-Earned'), await response.json()];
            }""", answers)
            assert result[:2] == [200, "1"], result
            dialog = page.get_by_role("dialog", name="Completion rewards")
            expect(dialog).to_be_visible()
            assert dialog.get_by_role("heading", level=3).count() == 2
            expect(dialog.get_by_text("<b>Earned puzzle</b>", exact=True)).to_be_visible()
            expect(dialog.get_by_role("img", name="Blue landscape").first).to_be_visible()
            assert dialog.evaluate("(node) => node.getBoundingClientRect().width <= innerWidth")
            page.keyboard.press("Escape")
            expect(dialog).to_be_hidden()
            page.reload()
            expect(dialog).to_be_hidden()
            csrf = page.locator("#completion-reward-dialog").get_attribute("data-csrf")
            assert status(player.post("/web/rewards/reveal", form={"csrf": csrf})).json()["rewards"] == []
            repeated = status(player.post("/api/puzzles/two/progress", data={"answers": answers}))
            assert "x-puzzary-rewards-earned" not in repeated.headers

            assert {reward["scope"] for reward in status(player.get("/api/rewards")).json()["rewards"]} == {"puzzle", "series"}
            awarded = status(player.post("/api/puzzles/added/progress", data={"answers": answers}))
            assert awarded.headers["x-puzzary-rewards-earned"] == "1"
            earned = status(player.get("/api/rewards")).json()["rewards"]
            assert {reward["scope"] for reward in earned} == {"puzzle", "series", "collection"}
            assert status(outsider.get("/api/rewards")).json()["rewards"] == []
            image_url = next(reward["image_url"] for reward in earned if reward["scope"] == "series")
            asset = status(player.get(image_url))
            assert asset.headers["content-type"] == "image/webp"
            assert Image.open(BytesIO(asset.body())).width == 480
            status(outsider.get(image_url), 404)
            status(page.goto("/rewards"))
            expect(page.get_by_role("heading", name="My rewards")).to_be_visible()
            expect(page.get_by_text("<b>Earned collection</b>", exact=True)).to_be_visible()
            with SessionLocal() as db:
                collection = db.get(PuzzleCollection, "portfolio")
                collection.viewers = []
                db.commit()
            assert {row["scope"] for row in status(player.get("/api/rewards")).json()["rewards"]} == {"puzzle", "series"}

            status(editor.goto(scope_paths["series"]))
            csrf = editor.locator("input[name=csrf]").first.input_value()
            status(admin.post(scope_paths["series"], form={"csrf": csrf, "action": "clear"}, max_redirects=0), 303)
            status(player.get(image_url), 404)
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        engine.dispose()

print("Reward editing, image safety, overlapping scopes, offline reconciliation, one-time reveal, privacy, and review passed.")
