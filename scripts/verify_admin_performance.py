"""Measure authenticated admin routes and enforce size and query budgets."""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from statistics import median
from threading import Lock, Thread
from time import perf_counter, sleep

from qa_runtime import qa_directory


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--words", type=int, default=6000)
parser.add_argument("--samples", type=int, default=7)
parser.add_argument("--port", type=int, default=8842)
parser.add_argument("--report-only", action="store_true")
parser.add_argument("--browser", action="store_true", help="Also measure concurrent Chromium tabs and verify the puzzle picker.")
args = parser.parse_args()
if args.words < 100 or args.samples < 2:
    parser.error("Use at least 100 words and 2 samples.")
root = qa_directory("admin-performance")
path = root / "admin.sqlite"
path.unlink(missing_ok=True)
BASE = f"http://127.0.0.1:{args.port}"
os.environ.update(DATABASE_URL=f"sqlite:///{path.as_posix()}", UPLOAD_DIR=str(root / "uploads"),
                  APP_BASE_URL=BASE, SESSION_SECRET="isolated-admin-performance")

import requests
import uvicorn
from sqlalchemy import event, func, insert, select, update

from app.database import Base, SessionLocal, engine
from app.main import app, hash_password
from app.models import DictionaryDefinition, DictionaryWord, Puzzle, PuzzleSeries, PuzzleTag, User, WordBank, WordBankWord, dictionary_word_tag_links
from app.puzzles import get_puzzle_type


def fixtures():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        admin = User(display_name="Perf admin", password_hash=hash_password("Performance-password-123"),
                     is_active=True, is_admin=True)
        db.add(admin)
        db.add(User(display_name="Perf player", password_hash=admin.password_hash,
                    is_active=True, permissions_initialized=True))
        db.flush()
        db.execute(insert(DictionaryWord), [
            {"id": n, "word": f"term{n:06d}", "display_text": f"Term {n}"}
            for n in range(1, args.words + 1)
        ])
        db.execute(insert(DictionaryDefinition), [
            {"word_id": n, "definition": "A representative definition.",
             "properties": {"clues": ["Authored clue"]} if n % 2 else {}}
            for n in range(1, args.words + 1) if n % 7
        ])
        db.execute(insert(PuzzleTag), [
            {"id": n, "name": f"Tag {n:05d}", "tag_type": "General", "slug": f"tag-{n}"}
            for n in range(1, max(30, args.words // 6))
        ])
        db.execute(insert(dictionary_word_tag_links), [{"word_id": n, "tag_id": 1}
                   for n in range(1, args.words // 2 + 1)])
        automatic = WordBank(name="Performance automatic", slug="perf-auto", payload={"mode": "automatic"},
                             tags=[db.get(PuzzleTag, 1)])
        manual = WordBank(name="Performance manual", slug="perf-manual")
        db.add_all([automatic, manual, PuzzleSeries(id="perf-series", title="Performance series", created_by_id=admin.id)])
        db.flush()
        db.execute(insert(WordBankWord), [{"word_bank_id": manual.id, "word_id": n, "position": n}
                                        for n in range(1, args.words // 2 + 1)])
        db.execute(insert(Puzzle), [
            {"id": f"perf{n:06d}", "puzzle_type": "maze", "difficulty": "easy", "title": f"Puzzle {n}",
             "theme": "General", "created_by_id": admin.id, "puzzle_metadata": {},
             "print_payload": {}, "play_payload": {}, "solution_payload": {}}
            for n in range(1, args.words // 5 + 15)
        ])
        ids = admin.id, automatic.id, manual.id
        db.commit()
        return ids


lock = Lock()
queries = active = peak = loaded_words = 0


@event.listens_for(engine, "before_cursor_execute")
def record_query(*_):
    global queries
    with lock:
        queries += 1


@event.listens_for(DictionaryWord, "load")
def record_word_load(*_):
    global loaded_words
    with lock:
        loaded_words += 1


@event.listens_for(engine, "checkout")
def checkout(*_):
    global active, peak
    with lock:
        active += 1
        peak = max(peak, active)


@event.listens_for(engine, "checkin")
def checkin(*_):
    global active
    with lock:
        active -= 1


def timed(client, route):
    start = perf_counter()
    response = requests.get(BASE + route, cookies=client.cookies, allow_redirects=False, timeout=90)
    assert response.status_code == 200, (route, response.status_code)
    return round((perf_counter() - start) * 1000, 1), len(response.content), response.text


def p95(times):
    return sorted(times)[math.ceil(0.95 * len(times)) - 1]


async def browser_tabs():
    from playwright.async_api import async_playwright, expect

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()

        async def login():
            context = await browser.new_context(base_url=BASE)
            response = await context.request.post("/login", form={
                "username": "Perf admin", "password": "Performance-password-123",
            }, max_redirects=0)
            assert response.status == 303
            return context

        context = await login()
        for count in (1, 2, 5, 10):
            pages = [await context.new_page() for _ in range(count)]
            requests_seen = []
            for page in pages:
                page.on("request", lambda request: requests_seen.append(request.resource_type))

            async def navigate(page, url):
                start = perf_counter()
                response = await page.goto(url, wait_until="domcontentloaded", timeout=90000)
                assert response.ok
                return round((perf_counter() - start) * 1000, 1)

            times = await asyncio.gather(*(navigate(page, "/admin" if i % 2 == 0 else "/library")
                                           for i, page in enumerate(pages)))
            await asyncio.gather(*(page.wait_for_load_state("load") for page in pages))
            before_idle = len(requests_seen)
            await asyncio.sleep(2)
            visibility = await asyncio.gather(*(page.evaluate("document.visibilityState") for page in pages))
            print(json.dumps(dict(browser_tabs=count, median_ms=median(times), slowest_ms=max(times),
                                  hidden=visibility.count("hidden"), idle_requests=len(requests_seen) - before_idle)),
                  flush=True)
            await asyncio.gather(*(page.close() for page in pages))

        # Separate sessions serve as a control for two tabs sharing a cookie.
        other = await login()
        controls = await asyncio.gather(context.new_page(), other.new_page())
        control_times = await asyncio.gather(*(navigate(page, "/admin") for page in controls))
        print(json.dumps(dict(browser_separate_sessions=2, median_ms=median(control_times))), flush=True)
        if not args.report_only:
            page = controls[0]
            await page.goto("/admin/publishing?new=1")
            await page.get_by_role("searchbox", name="Search puzzles").fill("perf000001")
            option = page.locator('#issue-puzzle-picker option[value="perf000001"]')
            await expect(option).to_have_count(1)
            await page.locator("#issue-puzzle-picker").select_option("perf000001")
            await page.get_by_role("button", name="+ Add puzzle").click()
            await expect(page.locator("#issue-sections")).to_contain_text("Puzzle 1")
            await page.goto("/admin/puzzles?q=perf000001")
            form = page.locator('form[action$="/perf000001/metadata"]')
            await form.locator('textarea[name="completion_message"]').fill("Saved from the browser")
            async with page.expect_response("**/perf000001/metadata") as saved:
                await form.get_by_role("button", name="Save", exact=True).click()
            assert (await saved.value).ok
            await expect(form.locator('textarea[name="completion_message"]')).to_have_value("Saved from the browser")
            await verify_background_group(context)
        await browser.close()


async def verify_background_group(context):
    maze = get_puzzle_type("maze").generator("", "easy", None, "admin-perf",
                                            {"maze_size": "custom", "custom_width": 5, "custom_height": 5})
    with SessionLocal() as db:
        puzzle = db.get(Puzzle, "perf000001")
        puzzle.play_payload = maze.play_payload
        puzzle.print_payload = maze.print_payload
        puzzle.solution_payload = maze.solution_payload
        db.commit()
    response = await context.request.post("/api/puzzles/perf000001/groups", data={})
    assert response.ok
    group = await response.json()
    page = await context.new_page()
    await page.add_init_script("""window.qaHidden = true;
        Object.defineProperty(document, 'hidden', {get: () => window.qaHidden});""")
    await page.route_web_socket("**/presence/ws", lambda socket: socket.close())
    group_requests = []
    page.on("request", lambda request: group_requests.append(request.url)
            if f"/api/groups/{group['id']}" in request.url else None)
    await page.goto(group["url"])
    await page.wait_for_function("document.querySelector('[data-group]') !== null")
    await asyncio.sleep(4)
    assert not any(url.endswith("/presence") for url in group_requests), group_requests
    assert len(group_requests) <= 1, group_requests
    async with page.expect_request(lambda request: f"/api/groups/{group['id']}?focus=" in request.url, timeout=2500):
        await page.evaluate("window.qaHidden = false; document.dispatchEvent(new Event('visibilitychange'));")
    print("Background Group Solve polling was quiet and reconciled on return.", flush=True)
    await page.close()


def run():
    global peak
    admin_id, automatic_id, manual_id = fixtures()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, access_log=False, log_level="warning"))
    worker = Thread(target=server.run, daemon=True)
    worker.start()
    try:
        for _ in range(100):
            if server.started:
                break
            sleep(.1)
        assert server.started
        client = requests.Session()
        response = client.post(BASE + "/login",
                               data={"username": "Perf admin", "password": "Performance-password-123"},
                               allow_redirects=False, timeout=10)
        assert response.status_code == 303 and response.headers["location"] == "/library"
        with SessionLocal() as db:
            dictionary_count = db.scalar(select(func.count(DictionaryWord.id)))
        for layout in ("new", "old"):
            with SessionLocal() as db:
                db.execute(update(User).where(User.id == admin_id).values(admin_layout=layout))
                db.commit()
            for route in ("/admin", "/admin/puzzles?page=2&page_size=10", "/admin/puzzles?q=Puzzle+7",
                          "/admin/dictionary", "/admin/dictionary?q=term00001", "/admin/tags",
                          "/admin/tags/1", "/admin/puzzles/perf000001/edit", "/admin/settings", "/admin/activity",
                          "/admin/series", "/admin/series/perf-series", "/admin/publishing", "/admin/publishing?new=1",
                          f"/admin/word-banks/{automatic_id}", f"/admin/word-banks/{manual_id}?page=2"):
                before = queries
                words_before = loaded_words
                peak = 0
                results = [timed(client, route) for _ in range(args.samples)]
                times = [item[0] for item in results]
                query_mean = (queries - before) / args.samples
                print(json.dumps(dict(layout=layout, route=route, first_ms=times[0], median_ms=median(times),
                                      p95_ms=p95(times),
                                      bytes=results[-1][1], queries=query_mean, connections=peak)), flush=True)
                if not args.report_only:
                    assert peak == 1, (route, peak)
                    if route == "/admin":
                        assert query_mean <= 40, query_mean
                        assert loaded_words - words_before <= 8 * args.samples
                        assert f">{dictionary_count}</strong><span>Dictionary words" in results[-1][2]
                    if "page_size=10" in route:
                        assert results[-1][2].count("/metadata\"") == 10
                    if route == "/admin/tags/1":
                        assert results[-1][2].count('href="/admin/dictionary/') == 50
                    if route == "/admin/publishing?new=1":
                        assert results[-1][2].count('<option value="perf') <= 30
                    if route.startswith("/admin/word-banks/"):
                        assert results[-1][2].count('class="row"') == 50
            saves = []
            for _ in range(args.samples):
                start = perf_counter()
                saved = client.post(BASE + "/admin/puzzles/perf000001/metadata",
                                    data={"completion_message": "Benchmark saved", "return_to": "/admin/puzzles?page=2"},
                                    allow_redirects=False, timeout=10)
                assert saved.status_code == 303 and saved.headers["Location"] == "/admin/puzzles?page=2"
                saves.append(round((perf_counter() - start) * 1000, 1))
            print(json.dumps(dict(layout=layout, action="save metadata", median_ms=median(saves),
                                  p95_ms=p95(saves))), flush=True)
        if not args.report_only:
            choices = client.get(BASE + "/admin/puzzle-options", params={"purpose": "series", "q": "perf000001"}, timeout=10)
            assert choices.ok and [item["id"] for item in choices.json()["items"]] == ["perf000001"]
            assert requests.get(BASE + "/admin/puzzle-options?purpose=series", timeout=10).status_code == 401
            with requests.Session() as player:
                assert player.post(BASE + "/login", data={"username": "Perf player", "password": "Performance-password-123"},
                                   allow_redirects=False, timeout=10).status_code == 303
                for purpose in ("series", "publishing"):
                    assert player.get(BASE + "/admin/puzzle-options", params={"purpose": purpose}, timeout=10).status_code == 403
        for count in (1, 2, 5, 10):
            peak = 0
            with ThreadPoolExecutor(max_workers=count) as workers:
                times = [result[0] for result in workers.map(lambda _: timed(client, "/admin"), range(count * 2))]
            print(json.dumps(dict(concurrent=count, median_ms=median(times), p95_ms=p95(times), connections=peak)),
                  flush=True)
            if not args.report_only:
                # The next client request can reach the server just before the
                # previous request's dependency cleanup releases its connection.
                assert peak <= count + 1
        if args.browser:
            asyncio.run(browser_tabs())
    finally:
        server.should_exit = True
        worker.join(10)


if __name__ == "__main__":
    run()
