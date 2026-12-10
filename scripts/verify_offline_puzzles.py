"""Browser coverage for secure offline downloads, persistence, sync, and conflicts."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from uuid import uuid4
import subprocess
import sys
import time

from itsdangerous import TimestampSigner
from playwright.sync_api import sync_playwright

from qa_runtime import qa_directory


ROOT = Path(__file__).resolve().parents[1]
QA_ROOT = qa_directory("offline-puzzles")
DATABASE = QA_ROOT / "offline.sqlite"
DATABASE.unlink(missing_ok=True)
PLUGIN_ROOT = QA_ROOT / "plugins"
PACKAGE = PLUGIN_ROOT / "offline_test"
(PACKAGE / "templates" / "puzzle_types").mkdir(parents=True, exist_ok=True)
(PACKAGE / "static").mkdir(parents=True, exist_ok=True)
(PACKAGE / "puzzary-plugin.json").write_text(json.dumps({
    "schema": "puzzary.plugin.v1", "api_version": "1", "slug": "offline_test",
    "name": "Offline Test", "version": "1.0.0", "entrypoint": "plugin.py",
    "templates": "templates", "static": "static",
}), encoding="utf-8")
(PACKAGE / "plugin.py").write_text("""
from app.puzzles import GeneratedPuzzle, PuzzleType, register_puzzle_type
def normalize(payload, solution):
    answers = getattr(payload, 'answers', {}) if payload is not None else {}
    return {'answers': {str(k): str(v) for k, v in answers.items()} if isinstance(answers, dict) else {}}
def count(progress, solution):
    return (1 if (progress or {}).get('answers', {}).get('value') == solution.get('answer') else 0, 1)
def offline_solution(solution):
    return {'answers': {'value': str(solution.get('answer', ''))}}
def offline_parts(solution):
    return {'entry-1': offline_solution(solution)}
def offline_game_data(solution):
    return {'public_board': 'downloaded-board'}
def generate(*args, **kwargs):
    return GeneratedPuzzle('Offline test', 'Enter a value.', {}, {}, {'answer':'correct'}, [], {})
register_puzzle_type(PuzzleType(slug='offline_test', label='Offline Test', generator=generate,
    source_builder=lambda *_: {}, answer_checker=lambda answer, solution: (False,1,0),
    progress_normalizer=normalize, progress_counter=count, supports_print=False,
    play_script='/plugins/offline_test/static/play.js?v=1', supports_offline=True,
    offline_progress_fields=('answers',), offline_validation='solution_hash',
    offline_solution_state=offline_solution, offline_solution_parts=offline_parts,
    offline_game_data=offline_game_data, offline_notes='Progress and checks work offline.'))
""", encoding="utf-8")
(PACKAGE / "templates" / "puzzle_types" / "offline_test.html").write_text("""
<div class="offline-test" data-answers='{{ progress_answers | tojson }}' data-progress-url="/api/puzzles/{{ puzzle.id }}/progress">
  <label>Value <input data-offline-value autocomplete="off"></label>
  <button type="button" data-offline-check>Check</button>
  <p class="muted" role="status" data-test-status>Ready.</p>
</div>
""", encoding="utf-8")
(PACKAGE / "static" / "play.js").write_text("""
(() => { const root=document.querySelector('.offline-test'); if(!root)return;
const input=root.querySelector('input'),status=root.querySelector('[data-test-status]');
try{input.value=JSON.parse(root.dataset.answers||'{}').value||'';}catch(_e){}
window.PuzzarySolo?.register({read:()=>({value:input.value}),apply:state=>{input.value=state.answers?.value||'';}});
root.querySelector('[data-offline-check]').addEventListener('click',()=>window.PuzzarySolo?.action('check'));
input.addEventListener('change',async()=>{const value=input.value;const r=await fetch(root.dataset.progressUrl,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({answers:{value}})});if(input.value===value)status.textContent=r.ok?'Saved.':'Save failed.';});root.dataset.ready='true'; })();
""", encoding="utf-8")

PORT = os.environ.get("PUZZARY_OFFLINE_QA_PORT", "8823")
BROWSER = os.environ.get("PUZZARY_OFFLINE_QA_BROWSER", "chromium")
BASE = f"http://127.0.0.1:{PORT}"
os.environ.update({
    "DATABASE_URL": f"sqlite:///{DATABASE.as_posix()}",
    "SESSION_SECRET": "isolated-offline-test-secret",
    "UPLOAD_DIR": str(QA_ROOT / "uploads"),
    "APP_BASE_URL": BASE,
    "PUZZARY_PLUGIN_DIR": str(PLUGIN_ROOT),
})

from app.database import Base, SessionLocal, engine
from app.main import SESSION_SECRET, hash_password, issue_api_token
from app.models import (
    CompletionReward, EarnedReward, Puzzle, PuzzleCollection, PuzzleCollectionEntry, PuzzleProgress,
    PuzzleSeries, PuzzleSeriesEntry, User,
)
from app.permissions import initialize_permissions


Base.metadata.drop_all(engine)
Base.metadata.create_all(engine)
with SessionLocal() as db:
    admin = User(display_name="Offline Admin", is_admin=True, is_active=True, session_version=1,
                 password_hash=hash_password("Offline-test-123"))
    player = User(display_name="Offline Player", is_admin=False, is_active=True, session_version=1,
                  password_hash=hash_password("Offline-test-123"))
    db.add_all([admin, player])
    db.commit()
    initialize_permissions(db)
    db.refresh(admin)
    db.refresh(player)
    admin_id, user_id = admin.id, player.id
    token = issue_api_token(db, player)
    common = dict(puzzle_type="offline_test", theme="qa", difficulty="easy", prompt="Public prompt",
                  print_payload={}, play_payload={"kind": "offline_test"},
                  solution_payload={"answer": "correct", "secret": "NEVER_CACHE_THIS_SOLUTION"},
                  source="test", created_by_id=admin_id)
    db.add_all([
        Puzzle(id="offline-public", title="Offline Public", puzzle_metadata={}, **common),
        Puzzle(id="offline-protected", title="Offline Protected", puzzle_metadata={}, access_password_hash=hash_password("Puzzle-test-123"), **common),
        Puzzle(id="offline-hidden", title="Offline Hidden", puzzle_metadata={"visibility": "unlisted"}, **common),
        Puzzle(id="offline-disabled", title="Offline Disabled", puzzle_metadata={"offline_disabled": True}, **common),
        Puzzle(id="offline-scheduled", title="Offline Scheduled", puzzle_metadata={}, publish_at=datetime.now(timezone.utc) + timedelta(days=1), **common),
        Puzzle(id="offline-reward", title="Offline Reward", puzzle_metadata={}, **common),
        CompletionReward(scope="puzzle", scope_id="offline-reward", message="Offline solve accepted"),
        Puzzle(id="offline-account", title="Holiday Account", puzzle_metadata={}, **common),
        Puzzle(id="offline-device", title="Offline Only This Device", puzzle_metadata={}, **common),
        Puzzle(id="offline-series", title="Series opener", puzzle_metadata={}, **common),
        Puzzle(id="offline-series-locked", title="Series locked", puzzle_metadata={}, **common),
        Puzzle(id="offline-later", title="Holiday Later", puzzle_metadata={},
               publish_at=datetime.now(timezone.utc) + timedelta(days=1), **common),
        PuzzleCollection(id="offline-col", title="Offline collection", visibility="public", created_by_id=admin_id),
        PuzzleCollection(id="offline-private-col", title="Private Offline collection", visibility="restricted", created_by_id=admin_id),
        PuzzleSeries(id="offline-series-group", title="Offline series", require_previous=True, created_by_id=admin_id),
    ])
    db.flush()
    db.add_all([
        PuzzleCollectionEntry(collection_id="offline-col", puzzle_id="offline-account", position=1),
        PuzzleCollectionEntry(collection_id="offline-private-col", puzzle_id="offline-series", position=1),
        PuzzleSeriesEntry(series_id="offline-series-group", puzzle_id="offline-series", position=1),
        PuzzleSeriesEntry(series_id="offline-series-group", puzzle_id="offline-series-locked", position=2),
    ])
    db.commit()


def session_cookie(user_id: int) -> str:
    payload = base64.b64encode(json.dumps({"user_id": user_id, "session_version": 1}).encode())
    return TimestampSigner(SESSION_SECRET).sign(payload).decode()


def start_server():
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", PORT],
        cwd=ROOT, env=os.environ.copy(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def set_connection(context, offline):
    global server
    if BROWSER == "chromium":
        context.set_offline(offline)
        return
    # On these desktop runners Playwright can interrupt the navigation before
    # the service worker sees it. Stop the fixture server instead.
    if offline:
        if server.poll() is None:
            server.terminate()
            server.wait(timeout=10)
        return
    if server.poll() is not None:
        server = start_server()
    for _ in range(120):
        try:
            if context.request.get(BASE + "/health").ok:
                break
        except Exception:
            time.sleep(.1)
    else:
        raise RuntimeError("Offline QA server did not restart")
    for page in context.pages:
        page.evaluate('dispatchEvent(new Event("online"))')


server = start_server()
try:
    with sync_playwright() as playwright:
        browser = getattr(playwright, BROWSER).launch(headless=True)
        desktop = browser.new_context(service_workers="allow", viewport={"width": 1280, "height": 900})
        desktop.add_cookies([{"name": "session", "value": session_cookie(user_id), "url": BASE}])
        admin_context = browser.new_context()
        admin_context.add_cookies([{"name": "session", "value": session_cookie(admin_id), "url": BASE}])
        page = desktop.new_page()
        for _ in range(120):
            try:
                if desktop.request.get(BASE + "/health").ok:
                    break
            except Exception:
                time.sleep(.1)
        else:
            raise RuntimeError("Offline QA server did not start")

        page.goto(BASE + "/puzzles/offline-public")
        page.wait_for_function("navigator.serviceWorker && navigator.serviceWorker.ready")
        page.reload()
        page.wait_for_function("Boolean(navigator.serviceWorker.controller)")
        assert page.locator("[data-offline-download]").count() == 1
        page.locator("[data-offline-download]").click()
        page.wait_for_function("document.querySelector('[data-offline-download]').dataset.downloaded === 'true'")

        cached_text = page.evaluate("""async () => { let text=''; for (const name of await caches.keys()) { const cache=await caches.open(name); for (const request of await cache.keys()) text += await (await cache.match(request)).clone().text(); } return text; }""")
        assert "NEVER_CACHE_THIS_SOLUTION" not in cached_text
        assert "Admin Solution" not in cached_text
        assert "Offline solve accepted" not in cached_text
        assert "downloaded-board" in cached_text

        assert desktop.request.get(BASE + "/api/puzzles/offline-protected/offline-package").status == 423
        assert desktop.request.get(BASE + "/api/puzzles/offline-hidden/offline-package").status == 409
        disabled = desktop.request.get(BASE + "/api/puzzles/offline-disabled/offline-package")
        assert disabled.status == 409 and "disabled" in disabled.text().lower() and "digest" not in disabled.text().lower() and "game_data" not in disabled.text().lower()
        enabled = admin_context.request.post(BASE + "/admin/puzzles/offline-disabled/metadata", form={
            "category_id": 0, "completion_message": "", "visibility": "public", "offline_allowed": "true",
        }, max_redirects=0)
        assert enabled.status == 303 and desktop.request.get(BASE + "/api/puzzles/offline-disabled/offline-package").ok
        disabled_again = admin_context.request.post(BASE + "/admin/puzzles/offline-disabled/metadata", form={
            "category_id": 0, "completion_message": "", "visibility": "public", "offline_allowed": "false",
        }, max_redirects=0)
        assert disabled_again.status == 303
        blocked_again = desktop.request.get(BASE + "/api/puzzles/offline-disabled/offline-package")
        assert blocked_again.status == 409 and "digest" not in blocked_again.text().lower()
        assert desktop.request.get(BASE + "/api/puzzles/offline-scheduled/offline-package").status == 403

        set_connection(desktop, True)
        page.goto(BASE + "/puzzles/offline-public", wait_until="domcontentloaded")
        assert "Offline copy" in page.locator("body").inner_text()
        page.wait_for_function("document.querySelector('.offline-test')?.dataset.ready === 'true'")
        page.locator("[data-offline-value]").fill("wrong")
        page.locator("[data-offline-check]").click()
        page.wait_for_function("document.querySelector('[data-test-status]').textContent.includes('not complete')")
        page.locator("[data-offline-value]").fill("correct")
        page.locator("[data-offline-check]").click()
        page.wait_for_function("document.querySelector('[data-test-status]').textContent.includes('checks out offline')")
        part_result = page.evaluate("PuzzaryOfflineCheck({answers:{value:'correct'}}, 'entry-1')")
        assert part_result["available"] and part_result["correct"]
        page.locator("[data-offline-value]").fill("device-value")
        page.locator("[data-offline-value]").blur()
        page.wait_for_function("document.querySelector('[data-test-status]').textContent === 'Saved.'")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function("document.querySelector('.offline-test')?.dataset.ready === 'true'")
        assert page.locator("[data-offline-value]").input_value() == "device-value"

        set_connection(desktop, False)
        page.wait_for_function("navigator.onLine")
        if BROWSER != "chromium":
            page.evaluate("window.PuzzaryDownloads.retry()")
        for _ in range(120):
            with SessionLocal() as db:
                progress = db.query(PuzzleProgress).filter_by(puzzle_id="offline-public", user_id=user_id).one_or_none()
                if progress and progress.progress_payload.get("answers", {}).get("value") == "device-value":
                    break
            time.sleep(.1)
        else:
            raise AssertionError("Offline progress did not synchronize")

        set_connection(desktop, True)
        page.locator("[data-offline-value]").fill("offline-conflict")
        page.locator("[data-offline-value]").blur()
        page.wait_for_function("document.querySelector('[data-test-status]').textContent === 'Saved.'")
        with SessionLocal() as db:
            progress = db.query(PuzzleProgress).filter_by(puzzle_id="offline-public", user_id=user_id).one()
            progress.progress_payload = {"answers": {"value": "other-device"}}
            progress.updated_at = datetime.now(timezone.utc) + timedelta(seconds=1)
            db.commit()
        set_connection(desktop, False)
        page.wait_for_timeout(500)
        page.goto(BASE + "/offline")
        assert page.locator("[data-offline-list]").count() == 1, page.locator("body").inner_text()
        page.locator("[data-offline-sync]").click()
        page.wait_for_function("document.querySelector('[data-offline-list]')?.textContent.includes('Progress changed')")
        page.locator('[data-conflict="server"]').click()
        page.wait_for_function("!document.querySelector('[data-conflict]')")

        set_connection(desktop, True)
        page.goto(BASE + "/puzzles/offline-public", wait_until="domcontentloaded")
        page.wait_for_function("document.querySelector('.offline-test')?.dataset.ready === 'true'")
        assert page.locator("[data-offline-value]").input_value() == "other-device"
        set_connection(desktop, False)
        page.goto(BASE + "/puzzles/offline-reward")
        page.locator("[data-offline-download]").click()
        page.wait_for_function("document.querySelector('[data-offline-download]').dataset.downloaded === 'true'")
        # Disconnect the isolated server as well as the page so worker fetches cannot reach it.
        server.terminate()
        server.wait(timeout=10)
        set_connection(desktop, True)
        page.goto(BASE + "/puzzles/offline-reward", wait_until="domcontentloaded")
        page.wait_for_function("document.querySelector('.offline-test')?.dataset.ready === 'true'")
        page.locator("[data-offline-value]").fill("correct")
        with page.expect_response(lambda response: response.url.endswith("/offline-reward/progress")) as saved:
            page.locator("[data-offline-value]").blur()
        assert saved.value.status == 202, saved.value.status
        assert saved.value.headers["x-puzzary-offline"] == "queued"
        with SessionLocal() as db:
            assert db.query(EarnedReward).count() == 0

        server = start_server()
        for _ in range(120):
            try:
                if desktop.request.get(BASE + "/health").ok:
                    break
            except Exception:
                time.sleep(.1)
        else:
            raise RuntimeError("Offline QA server did not restart")
        set_connection(desktop, False)
        page.goto(BASE + "/offline")
        page.get_by_role("dialog", name="Completion rewards").get_by_text("Offline solve accepted").wait_for()
        page.get_by_role("dialog", name="Completion rewards").get_by_role("button", name="Close", exact=True).click()
        page.reload()
        assert not page.get_by_role("dialog", name="Completion rewards").is_visible()
        with SessionLocal() as db:
            assert db.query(EarnedReward).count() == 1

        mobile = browser.new_context(service_workers="allow", viewport={"width": 390, "height": 844},
                                     is_mobile=BROWSER != "firefox", has_touch=True)
        mobile.add_cookies([{"name": "session", "value": session_cookie(user_id), "url": BASE}])
        mobile_page = mobile.new_page()
        mobile_page.goto(BASE + "/offline")
        assert mobile_page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        api_url = BASE + "/api/offline/downloads"
        automation = playwright.request.new_context(extra_http_headers={"Authorization": f"Bearer {token}"})
        anonymous = playwright.request.new_context()
        assert anonymous.get(api_url).status == 401
        assert automation.get(api_url).json()["enabled"] is False
        assert desktop.request.put(api_url + "/enabled", data={"enabled": True}).status == 403
        assert "Private Offline collection" not in automation.get(api_url + "/choices").text()
        scope = {"name": "Standalones", "simple": {"standalone": True}}
        preview = automation.post(api_url + "/preview", data=scope).json()
        assert {item["id"] for item in preview["puzzles"]} == {"offline-public", "offline-reward", "offline-device"}

        series_rule = {"name": "Series", "simple": {"series": ["offline-series-group"]}}
        preview = automation.post(api_url + "/preview", data=series_rule).json()
        assert [item["id"] for item in preview["puzzles"]] == ["offline-series"]

        def condition(field, comparison, *values):
            return {"op": "condition", "field": field, "comparison": comparison, "values": list(values)}

        advanced = {
            "name": "Account holiday", "mode": "advanced",
            "advanced": {"op": "all", "children": [
                condition("type", "is", "offline_test"),
                condition("collection", "is", "offline-col"),
                condition("creator", "is", str(admin_id)),
                condition("title", "contains", "Holiday"),
                {"op": "not", "children": [{"op": "any", "children": [
                    condition("title", "starts_with", "Ignore"),
                    condition("title", "is", "Unrelated"),
                ]}]},
            ]},
        }
        preview = automation.post(api_url + "/preview", data=advanced).json()
        assert [item["id"] for item in preview["puzzles"]] == ["offline-account"]
        invalid = {"name": "Malformed", "mode": "advanced", "advanced": {"op": "not", "children": []}}
        assert automation.post(api_url + "/preview", data=invalid).status == 422
        for puzzle_id in ("offline-protected", "offline-hidden", "offline-scheduled", "offline-series-locked"):
            assert automation.put(api_url + "/pins", data={"puzzle_ids": [puzzle_id]}).status in (404, 409)

        account_id, overlap_id = str(uuid4()), str(uuid4())
        assert automation.put(api_url + "/rules/" + account_id, data=advanced).ok
        overlap = {"name": "Collection picks", "simple": {"collections": ["offline-col"]}}
        for _ in range(2):
            assert automation.put(api_url + "/rules/" + overlap_id, data=overlap).ok
        assert len(automation.get(api_url).json()["rules"]) == 2
        assert admin_context.request.get(api_url).json()["rules"] == []
        assert automation.post(api_url + "/selection", data={}).json()["matches"] == []
        assert automation.put(api_url + "/enabled", data={"enabled": True}).ok
        selected = automation.post(api_url + "/selection", data={}).json()
        assert len(selected["matches"]) == 1 and len(selected["matches"][0]["rules"]) == 2

        page.bring_to_front()
        page.goto(BASE + "/offline")
        page.get_by_role("button", name="Add auto-download").click()
        page.get_by_role("textbox", name="Name", exact=True).fill("Device title")
        page.locator("[data-rule-form] select[name=mode]").select_option("advanced")
        page.get_by_label("Value", exact=True).fill("Only This Device")
        page.get_by_role("button", name="Preview matches").click()
        page.get_by_text("1 matching puzzles. Offline Only This Device", exact=False).wait_for()
        page.get_by_role("button", name="Save rule").click()
        page.locator('[data-remove-offline="offline-device"]').wait_for()
        page.locator('[data-remove-offline="offline-account"]').wait_for()
        original_rule = page.locator("[data-rules-list] article").filter(has_text="Device title")
        original_rule.get_by_role("button", name="Duplicate", exact=True).click()
        page.get_by_role("textbox", name="Name", exact=True).fill("Duplicate device rule")
        page.get_by_role("button", name="Save rule").click()
        duplicate_rule = page.locator("[data-rules-list] article").filter(has_text="Duplicate device rule")
        duplicate_rule.get_by_role("button", name="Disable", exact=True).click()
        duplicate_rule.get_by_role("button", name="Enable", exact=True).wait_for()
        duplicate_rule.get_by_role("button", name="Delete", exact=True).click()
        duplicate_rule.wait_for(state="detached")
        page.locator('[data-remove-offline="offline-device"]').wait_for()
        assert original_rule.count() == 1
        mobile_page.bring_to_front()
        mobile_page.reload()
        mobile_page.locator('[data-remove-offline="offline-account"]').wait_for()
        assert mobile_page.locator('[data-remove-offline="offline-device"]').count() == 0
        assert mobile_page.locator('[data-remove-offline="offline-public"]').count() == 0

        mobile_page.goto(BASE + "/puzzles/offline-public")
        mobile_page.locator("[data-offline-target]").select_option("account")
        mobile_page.get_by_role("button", name="Mark for all devices").click()
        mobile_page.get_by_role("button", name="Unmark for all devices").wait_for()
        assert "offline-public" in automation.get(api_url).json()["pins"]

        with SessionLocal() as db:
            db.get(Puzzle, "offline-later").publish_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            db.add(PuzzleCollectionEntry(collection_id="offline-col", puzzle_id="offline-later", position=2))
            db.commit()
        mobile_page.goto(BASE + "/offline")
        mobile_page.locator('[data-remove-offline="offline-later"]').wait_for()
        page.bring_to_front()
        page.get_by_role("button", name="Check and retry downloads").click()
        page.locator('[data-remove-offline="offline-later"]').wait_for()

        assert automation.delete(api_url + "/rules/" + overlap_id).ok
        assert automation.put(api_url + "/rules/" + account_id, data=advanced | {"enabled": False}).ok
        assert automation.put(api_url + "/pins", data={"puzzle_ids": ["offline-public"], "marked": False}).ok
        page.reload()
        page.locator('[data-remove-offline="offline-later"]').wait_for()
        page.locator('[data-remove-offline="offline-account"]').click()
        page.locator('[data-remove-offline="offline-account"]').wait_for(state="detached")
        assert automation.put(api_url + "/rules/" + account_id, data=advanced).ok
        page.get_by_role("button", name="Check and retry downloads").click()
        page.locator('[data-remove-offline="offline-account"]').wait_for(state="detached")
        mobile.close()
        browser.close()
finally:
    server.terminate()
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()

print("Offline download security, persistence, synchronization, rules, device scopes, API intent, and responsive layouts passed.")
