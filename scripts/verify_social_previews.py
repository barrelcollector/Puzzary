"""Verify anonymous share pages, preview permissions, and cache invalidation."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

from qa_runtime import qa_directory

root = qa_directory("social-previews")
database = root / "previews.sqlite"
database.unlink(missing_ok=True)
os.environ.update({
    "DATABASE_URL": f"sqlite:///{database.as_posix()}",
    "APP_BASE_URL": "http://localhost:8828",
    "SESSION_SECRET": "isolated-social-preview-test",
    "UPLOAD_DIR": str(root / "uploads"),
})

from itsdangerous import TimestampSigner
from PIL import Image
from playwright.sync_api import Error, sync_playwright

from app.database import SessionLocal
from app.main import SESSION_SECRET, hash_password, hash_secret, issue_api_token
from app.models import AppSetting, Puzzle, PuzzleCollection, PuzzleGuestLink, PuzzleSeries, PuzzleSeriesEntry, PuzzleThumbnail, User
from app.schema_migrations import upgrade_database
from app.social_previews import CARD_SIZE, SocialPreview, puzzle_artwork, render_card


upgrade_database()
now = datetime.now(timezone.utc)
puzzle_examples = {
    "color": {"line_art": "invalid"},
    "cross_equations": {"cells": [[{"type": "symbol", "value": "+"}]]},
    "crossword": {"grid": [[{"open": True, "number": 1}, {"open": False, "letter": "Z"}]]},
    "jigsaw": {"show_reference": False, "rows": 4, "columns": 4},
    "maze": {"grid": [[{"walls": {"n": True, "s": True}}]], "settings": {"width": 1, "height": 1}},
    "minesweeper": {"width": 9, "height": 9, "mine_count": 10},
    "nonogram": {"size": 5, "row_clues": [[2], [3]], "column_clues": [[3], [1]]},
    "spell_it": {"entries": [{"slots": ["A", None, None, None, None]}]},
    "sudoku": {"grid": [[1, 0], [0, 0]], "givens": {"0,0": "1"}, "settings": {"grid_size": 2}},
    "takuzu": {"size": 6, "givens": {"0,0": "1", "1,0": "0"}},
    "word_pyramid": {"rows": [{"length": 3, "gimme": False, "given": "BAR"}, {"length": 4}]},
    "word_search": {"grid": ["WORD", "PLAY"], "words": ["WORD"]},
}
catalog = json.loads((Path(__file__).resolve().parents[1] / "app" / "official_plugins.json").read_text(encoding="utf-8"))
assert set(puzzle_examples) == {entry["slug"] for entry in catalog["plugins"]
                               if entry.get("package_type", "puzzle") == "puzzle"}
title = 'Lake & <trees> "at dusk"'
origin = "https://puzzles.example.test"
with SessionLocal() as db:
    owner = User(
        display_name="Preview Admin", is_admin=True, is_active=True, session_version=1,
        password_hash=hash_password("Isolated-preview-123"),
    )
    db.add(owner)
    db.flush()
    token = issue_api_token(db, owner)
    session = base64.b64encode(json.dumps({"user_id": owner.id, "session_version": 1}).encode())
    cookie = TimestampSigner(SESSION_SECRET).sign(session).decode()
    db.add(AppSetting(key="public_base_url", value=origin))

    for puzzle_id, options in {
        "scenic": {"title": title},
        "legacy": {},
        "private": {"puzzle_metadata": {"visibility": "private"}},
        "unlisted": {"puzzle_metadata": {"visibility": "unlisted"}, "public_share_preview": False},
        "unlisted-on": {"puzzle_metadata": {"visibility": "unlisted"}},
        "hidden": {"puzzle_metadata": {"hidden": True}},
        "draft": {"puzzle_metadata": {"draft": True}},
        "scheduled": {"publish_at": now + timedelta(days=1)},
        "archived": {"archived_at": now},
        "due": {"auto_archive_at": now},
        "password": {"access_password_hash": "test-password-hash"},
        "locked": {},
    }.items():
        values = {"title": f"Secret {puzzle_id}"} | options
        if puzzle_id != "legacy":
            values.setdefault("public_share_preview", True)
        db.add(Puzzle(
            id=puzzle_id, puzzle_type="maze", theme="Private theme", difficulty="easy",
            created_by_id=owner.id, prompt="Private prompt", print_payload={}, play_payload={},
            solution_payload={"solution": "Private solution"}, **values,
        ))
    for kind, payload in puzzle_examples.items():
        db.add(Puzzle(id=f"example-{kind}", puzzle_type=kind, title=f"Example {kind}",
                      theme="Demo", difficulty="easy", created_by_id=owner.id,
                      play_payload=payload, print_payload=payload, solution_payload={"secret": "Never share"},
                      public_share_preview=True))
    db.add(PuzzleSeries(
        id="landscapes", title="Landscapes & Water", description="Scenic puzzles.",
        public_share_preview=True, require_previous=True, created_by_id=owner.id,
    ))
    db.flush()
    db.add_all([
        PuzzleSeriesEntry(series_id="landscapes", puzzle_id="scenic", position=1),
        PuzzleSeriesEntry(series_id="landscapes", puzzle_id="locked", position=2),
        PuzzleCollection(id="public-collection", title="Lakes & Trails", description="An outdoor playlist.",
                         visibility="public", created_by_id=owner.id),
        PuzzleCollection(id="private-collection", title="Secret collection", description="Secret description",
                         visibility="restricted", created_by_id=owner.id),
        PuzzleGuestLink(id="public-invitation", puzzle_id="scenic", token_hash=hash_secret("public-test-invite"),
                        created_by_id=owner.id),
        PuzzleGuestLink(id="password-invite", puzzle_id="password", token_hash=hash_secret("password-test-invite"),
                        created_by_id=owner.id),
        PuzzleGuestLink(id="invitation", puzzle_id="legacy", token_hash=hash_secret("test-invitation"),
                        created_by_id=owner.id),
    ])
    db.commit()

artwork_source = BytesIO()
Image.new("RGB", (200, 200), "#ff3333").save(artwork_source, "PNG")
artwork = puzzle_artwork(lambda _: artwork_source.getvalue(), {})
assert artwork is not None
assert puzzle_artwork(lambda _: b"https://invalid.test/image.png", {}) is None
cover = BytesIO()
Image.new("RGB", (200, 200), "#ff3333").save(cover, "WEBP", lossless=True)
with SessionLocal() as db:
    db.add_all([PuzzleThumbnail(puzzle_id="scenic", image=cover.getvalue()),
                PuzzleThumbnail(puzzle_id="example-jigsaw", image=cover.getvalue())])
    db.get(PuzzleCollection, "public-collection").cover_image = cover.getvalue()
    db.commit()
with Image.open(BytesIO(render_card(SocialPreview(title, "Maze", origin, artwork)))) as rendered:
    assert rendered.size == CARD_SIZE
    assert rendered.getpixel((928, 315)) == (255, 51, 51)

base = "http://127.0.0.1:8828"
server = subprocess.Popen([
    sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
    "--port", "8828", "--root-path", "/games", "--no-access-log",
])
try:
    with sync_playwright() as playwright:
        anonymous = playwright.request.new_context(base_url=base)
        admin = playwright.request.new_context(base_url=base, extra_http_headers={"Cookie": f"session={cookie}"})
        api = playwright.request.new_context(base_url=base, extra_http_headers={"Authorization": f"Bearer {token}"})
        for _ in range(120):
            try:
                if anonymous.get("/health").ok:
                    break
            except Error:
                pass
            time.sleep(0.1)
        else:
            raise AssertionError("Server did not start")

        preview_path = "/puzzles/scenic/share"
        response = anonymous.get(preview_path + "?invite=private-token", headers={
            "Host": "untrusted.example.test", "X-Forwarded-Host": "forged.example.test",
            "X-Forwarded-Prefix": "/forged", "X-Forwarded-Proto": "http",
        })
        html = response.text()
        canonical = f"{origin}/games{preview_path}"
        assert response.ok and response.headers["cache-control"] == "no-store", html
        assert f'<link rel="canonical" href="{canonical}">' in html
        assert 'property="og:title" content="Lake &amp; &lt;trees&gt; &#34;at dusk&#34;"' in html
        assert 'property="og:description" content="Maze puzzle on Puzzary."' in html
        assert 'name="twitter:card" content="summary_large_image"' in html
        assert 'href="/games/puzzles/scenic?play=1"' in html
        assert all(value not in html for value in ("Private ", "private-token", "untrusted.", "forged"))
        image_url = re.search(r'property="og:image" content="([^"]+)"', html)[1]
        assert image_url.startswith(f"{canonical}/card.png?v=")
        image_path = image_url.removeprefix(origin + "/games")
        png = anonymous.get(image_path)
        assert png.ok and png.headers["content-type"] == "image/png"
        with Image.open(BytesIO(png.body())) as image:
            assert image.size == CARD_SIZE and image.format == "PNG"
            assert image.getpixel((928, 315)) == (255, 51, 51)

        direct = anonymous.get("/puzzles/scenic", max_redirects=0)
        assert direct.ok and image_url in direct.text()
        play = anonymous.get("/puzzles/scenic?play=1", max_redirects=0)
        assert play.status == 303 and "/login?return_to=" in play.headers["location"]
        assert 'property="og:title" content="Puzzary"' in anonymous.get("/puzzles/scenic?play=1").text()
        assert anonymous.get("/puzzles/legacy", max_redirects=0).status == 303
        assert 'property="og:title" content="Puzzary"' in anonymous.get("/puzzles/legacy").text()
        assert anonymous.get("/puzzles/unlisted-on/share").ok
        assert anonymous.get("/puzzles/unlisted-on").ok
        library = admin.get("/library?q=Example&limit=60").text()
        diagrams = set()
        for kind in puzzle_examples:
            assert f'data-library-puzzle="example-{kind}"' in library, kind
            if kind in {"maze", "minesweeper", "nonogram", "spell_it", "takuzu"}:
                assert f'/puzzles/example-{kind}/thumbnail' in library, kind
                assert admin.get(f"/puzzles/example-{kind}/thumbnail").ok, kind
            path = f"/puzzles/example-{kind}/share"
            assert anonymous.get(path).ok, kind
            response = anonymous.get(path + "/card.png")
            assert response.ok, kind
            with Image.open(BytesIO(response.body())) as card:
                crop = card.crop((720, 120, 1136, 510))
                diagrams.add(crop.tobytes())
                if kind == "jigsaw":
                    assert card.getpixel((928, 315)) != (255, 51, 51)
        assert len(diagrams) == len(puzzle_examples), "Expected distinct thumbnails for all twelve modules"
        invite = anonymous.get("/share/test-invitation")
        assert invite.ok and "og:url" not in invite.text()
        assert f'property="og:image" content="{origin}/games/static/brand/puzzary-512.png"' in invite.text()
        assert 'property="og:title" content="Puzzary"' in invite.text()

        telegram = {"User-Agent": "TelegramBot (like TwitterBot)"}
        shared = anonymous.get("/share/public-test-invite", headers=telegram)
        metadata = shared.text().split("</head>", 1)[0]
        assert shared.ok and image_url in metadata and canonical in metadata
        assert "public-test-invite" not in metadata and "Private prompt" not in shared.text()
        protected = anonymous.get("/share/password-test-invite", headers=telegram)
        assert 'property="og:title" content="Puzzary"' in protected.text()
        assert "Secret password" not in protected.text().split("</head>", 1)[0]
        collection = anonymous.get("/collections/public-collection", headers=telegram)
        assert collection.ok and "Lakes &amp; Trails" in collection.text() and "An outdoor playlist." in collection.text()
        assert 'href="/games/collections/public-collection?play=1"' in collection.text()
        collection_card = anonymous.get("/collections/public-collection/share/card.png", headers=telegram)
        assert collection_card.ok
        with Image.open(BytesIO(collection_card.body())) as image:
            assert image.size == CARD_SIZE and image.getpixel((928, 315)) == (255, 51, 51)
        assert anonymous.get("/collections/private-collection/share", headers=telegram).status == 404
        assert anonymous.get("/collections/private-collection/share/card.png", headers=telegram).status == 404

        private_body = anonymous.get("/puzzles/missing/share").text()
        for puzzle_id in ("legacy", "unlisted", "private", "hidden", "draft", "scheduled", "archived", "due", "password", "locked"):
            path = f"/puzzles/{puzzle_id}/share"
            result = anonymous.get(path)
            assert result.status == 404 and result.text() == private_body, puzzle_id
            assert anonymous.get(path + "/card.png?v=old").status == 404, puzzle_id
        series = anonymous.get("/series/landscapes/share")
        assert series.ok and "Landscapes &amp; Water" in series.text()
        assert "Scenic puzzles." in series.text() and "Secret locked" not in series.text()
        assert anonymous.get("/series/landscapes/share/card.png").ok
        assert anonymous.put("/api/puzzles/scenic/share-preview", data={"enabled": False}).status in {401, 403}
        puzzle_settings = admin.get("/admin/puzzles")
        series_settings = admin.get("/admin/series/landscapes")
        assert puzzle_settings.ok and 'name="public_share_preview"' in puzzle_settings.text()
        assert series_settings.ok and 'name="public_share_preview"' in series_settings.text()

        with SessionLocal() as db:
            db.get(Puzzle, "scenic").title = "Renamed landscape"
            db.commit()
        renamed = anonymous.get(preview_path).text()
        assert "Renamed landscape" in renamed and image_url not in renamed
        with SessionLocal() as db:
            db.delete(db.get(PuzzleThumbnail, "scenic"))
            db.commit()
        without_cover = anonymous.get(preview_path).text()
        assert re.search(r'property="og:image" content="([^"]+)"', renamed)[1] not in without_cover
        settings = admin.post("/admin/puzzles/unlisted-on/metadata", form={"public_share_preview": "false"}, max_redirects=0)
        assert settings.status == 303, settings.text()
        assert anonymous.get("/puzzles/unlisted-on/share/card.png").status == 404
        settings = api.put("/api/puzzles/unlisted-on/share-preview", data={"enabled": True})
        assert settings.ok and settings.json() == {
            "enabled": True, "url": f"{origin}/games/puzzles/unlisted-on/share",
        }, settings.text()
        assert anonymous.get("/puzzles/unlisted-on/share").ok
        settings = api.put("/api/puzzles/scenic/share-preview", data={"enabled": False})
        assert settings.ok and settings.json() == {"enabled": False, "url": None}
        assert anonymous.get(image_path).status == 404
        assert anonymous.get("/puzzles/scenic", max_redirects=0).status == 303
        assert anonymous.get("/puzzles/unlisted-on/share").ok
        settings = api.put("/api/series/landscapes/share-preview", data={"enabled": False})
        assert settings.ok and settings.json() == {"enabled": False, "url": None}, settings.text()
        assert anonymous.get("/series/landscapes/share/card.png").status == 404
finally:
    server.terminate()
    server.wait(timeout=15)

print("PASS: public social cards, generic restricted previews, proxy URLs, archive and series gates, and preview revocation")
