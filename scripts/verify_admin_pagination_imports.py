"""Large-library admin pagination, tag picker, layout, and import regression coverage."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from itsdangerous import TimestampSigner
from playwright.sync_api import sync_playwright
from sqlalchemy import func, select

from qa_runtime import qa_directory


ROOT = Path(__file__).resolve().parents[1]
admin_template_source = (ROOT / "app" / "templates" / "admin.html").read_text(encoding="utf-8")
assert "puzzle_import_result.items" not in admin_template_source
assert ".configuration.values" not in admin_template_source
assert "for tag in assignable_tags" not in admin_template_source
qa_root = qa_directory("admin-pagination-imports")
plugin_root = qa_root / "plugins"
fixture = plugin_root / "admin_fixture"
fixture.mkdir(parents=True, exist_ok=True)
(fixture / "puzzary-plugin.json").write_text(json.dumps({
    "schema": "puzzary.plugin.v1", "api_version": "1", "slug": "admin_fixture",
    "name": "Admin Fixture", "version": "1.0.0", "entrypoint": "plugin.py",
    "author": "Puzzary QA", "description": "Admin regression fixture.",
    "license": "Apache-2.0", "min_core_version": "0.1.0",
    "capabilities": ["puzzles.generate", "puzzles.play"], "requires": [],
}), encoding="utf-8")
(fixture / "plugin.py").write_text("""
from app.puzzles import GeneratedPuzzle, PuzzleType, register_puzzle_type
def generate(*args, **kwargs): return GeneratedPuzzle('Fixture', '', {'kind':'admin_fixture'}, {'kind':'admin_fixture'}, {'kind':'admin_fixture'}, [], {})
def source(*args, **kwargs): return {}
def check(*args, **kwargs): return False, 1, 0
def normalize(*args, **kwargs): return {'answers': {}}
def count(*args, **kwargs): return 0, 1
register_puzzle_type(PuzzleType('admin_fixture', 'Admin Fixture', generate, source, check, normalize, count))
""", encoding="utf-8")

os.environ.update({
    "DATABASE_URL": f"sqlite:///{(qa_root / 'admin.sqlite').as_posix()}",
    "SESSION_SECRET": "isolated-admin-pagination-secret",
    "UPLOAD_DIR": str(qa_root / "uploads"),
    "PUZZARY_PLUGIN_DIR": str(plugin_root),
})

from app.database import Base, SessionLocal, engine
from app.main import SESSION_SECRET, hash_password
from app.models import Puzzle, PuzzleTag, User


Base.metadata.drop_all(engine)
Base.metadata.create_all(engine)
with SessionLocal() as db:
    admin = User(
        display_name="Admin Performance QA", is_admin=True, is_active=True,
        session_version=1, password_hash=hash_password("Account-test-123"),
    )
    db.add(admin); db.flush(); admin_id = admin.id
    db.add_all([PuzzleTag(name=f"Tag {index:03d}", tag_type="General", slug=f"tag-{index:03d}") for index in range(40)])
    for index in range(65):
        db.add(Puzzle(
            id=f"admin-{index:03d}", puzzle_type="admin_fixture", title=f"Puzzle {index:03d}",
            theme="large-library", difficulty="easy" if index % 2 else "hard", prompt="Fixture",
            print_payload={"kind": "admin_fixture"}, play_payload={"kind": "admin_fixture"},
            solution_payload={"kind": "admin_fixture"}, puzzle_metadata={}, source="test",
            created_by_id=admin_id,
        ))
    db.commit()


def session_cookie(user_id: int) -> str:
    payload = base64.b64encode(json.dumps({"user_id": user_id, "session_version": 1}).encode())
    return TimestampSigner(SESSION_SECRET).sign(payload).decode()


def portable(origin: str, title: str, puzzle_type: str = "admin_fixture") -> dict:
    return {
        "schema": "puzzary.puzzle.item.v1", "origin": {"id": origin},
        "puzzle_type": puzzle_type, "title": title, "theme": "import", "difficulty": "easy",
        "prompt": "Imported fixture", "print_payload": {"kind": puzzle_type},
        "play_payload": {"kind": puzzle_type}, "solution_payload": {"kind": puzzle_type},
        "metadata": {}, "hints": [],
    }


base = "http://127.0.0.1:8921"
server = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8921"],
    cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
try:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_cookies([{"name": "session", "value": session_cookie(admin_id), "url": base}])
        for _ in range(100):
            try:
                if context.request.get(base + "/health").ok:
                    break
            except Exception:
                time.sleep(.1)
        else:
            raise RuntimeError("Admin QA server did not start")

        page = context.new_page(); page.set_default_timeout(7000)
        assert page.goto(base + "/admin/puzzles?page_size=10").ok
        assert page.locator(".admin-puzzle").count() == 10
        assert "65 matching puzzles" in page.locator(".admin-puzzle-filters").inner_text()
        assert page.locator(".pagination").get_by_text("Page 1 of 7").count() == 1
        assert page.goto(base + "/admin/puzzles?page=7&page_size=10").ok
        assert page.locator(".admin-puzzle").count() == 5
        assert page.goto(base + "/admin/puzzles?q=Puzzle+064&page_size=10").ok
        assert page.locator(".admin-puzzle").count() == 1 and "Puzzle 064" in page.locator(".admin-puzzle").inner_text()

        assert page.goto(base + "/admin/puzzles?page_size=10").ok
        first = page.locator(".admin-puzzle").first
        first.locator("[data-open-tag-picker]").click()
        first.locator("[data-tag-search]").fill("Tag 039")
        option = first.locator("[data-tag-results] button", has_text="Tag 039")
        option.wait_for(); option.click()
        assert first.locator('input[name="tag_ids"][value="40"]').count() == 1
        metadata_form = first.locator('form[action$="/metadata"]')
        tagged_puzzle_id = metadata_form.get_attribute("action").split("/")[-2]
        metadata_form.get_by_role("button", name="Save", exact=True).click()
        page.wait_for_url("**/admin/puzzles?page_size=10")
        with SessionLocal() as db:
            assert [tag.name for tag in db.get(Puzzle, tagged_puzzle_id).tags] == ["Tag 039"]
        tag_api = context.request.get(base + "/api/admin/tags?q=Tag+039&limit=5")
        assert tag_api.ok and tag_api.json()["items"][0]["name"] == "Tag 039"

        switched = context.request.post(base + "/admin/layout", form={"layout": "old", "return_to": "/admin/puzzles?page_size=10"})
        assert switched.ok
        assert "admin-layout-old" in switched.text()
        with SessionLocal() as db:
            assert db.get(User, admin_id).admin_layout == "old"
        context.request.post(base + "/admin/layout", form={"layout": "new", "return_to": "/admin/puzzles"})

        item = portable("retry-safe", "Retry Safe Import")
        form = {
            "source_text": json.dumps(item), "source_url": "", "source_api_token": "",
            "dry_run": "false", "duplicate_policy": "copy", "import_request_id": "same-render-retry",
        }
        imported = context.request.post(base + "/admin/puzzles/import", form=form)
        assert imported.ok and "Retry Safe Import" in imported.text() and "/ import" in imported.text()
        retried = context.request.post(base + "/admin/puzzles/import", form=form)
        assert retried.ok and "/ duplicate" in retried.text()
        with SessionLocal() as db:
            assert db.scalar(select(func.count(Puzzle.id)).where(Puzzle.title == "Retry Safe Import")) == 1

        invalid = context.request.post(base + "/admin/puzzles/import", form={
            "source_text": "{not-json", "dry_run": "false", "duplicate_policy": "skip",
            "import_request_id": "invalid-json",
        })
        assert invalid.ok and "not valid JSON" in invalid.text()

        bundle = {
            "schema": "puzzary.puzzle.bundle.v1",
            "items": [portable("partial-valid", "Partial Valid"), portable("partial-bad", "Partial Unsupported", "missing_fixture")],
        }
        partial = context.request.post(base + "/admin/puzzles/import", form={
            "source_text": json.dumps(bundle), "dry_run": "false", "duplicate_policy": "skip",
            "import_request_id": "partial-import",
        })
        assert partial.ok and "Partial Valid" in partial.text() and "Partial Unsupported" in partial.text()
        assert ">1</strong><span>Imported" in partial.text() and ">1</strong><span>Unsupported" in partial.text()
        browser.close()
finally:
    if server.poll() is None:
        server.terminate(); server.wait(timeout=15)

print("Admin pagination, searchable tags, persisted layouts, successful/invalid/partial imports, and retry idempotency passed.")
