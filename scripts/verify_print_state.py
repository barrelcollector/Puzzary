"""Verify blank and authorized current-state puzzle printing."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from tempfile import mkdtemp
from urllib.parse import urlencode

from playwright.sync_api import sync_playwright
from starlette.requests import Request


qa_root = Path(mkdtemp(prefix="puzzary-print-state-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(qa_root / 'state.sqlite').as_posix()}"
os.environ["SESSION_SECRET"] = "isolated-print-state-secret"
os.environ["UPLOAD_DIR"] = str(qa_root / "uploads")

from app.database import Base, SessionLocal, engine
from app.main import hash_password, printable_progress_state, puzzle_export_contract, render_puzzle_print_page
from app.models import GroupMember, GroupSolve, Puzzle, PuzzleProgress, User
from app.puzzles import get_puzzle_type
from datetime import datetime, timedelta, timezone
from dataclasses import replace


def request_for(puzzle_id: str, **query: str) -> Request:
    return Request({
        "type": "http",
        "method": "GET",
        "scheme": "http",
        "path": f"/puzzles/{puzzle_id}/print",
        "query_string": urlencode(query).encode(),
        "headers": [],
        "server": ("testserver", 80),
        "session": {},
    })


def add_puzzle(db, puzzle_id: str, generated, kind: str) -> Puzzle:
    puzzle = Puzzle(
        id=puzzle_id,
        puzzle_type=kind,
        title=f"Print {kind}",
        theme="",
        difficulty="easy",
        prompt=generated.prompt,
        print_payload=generated.print_payload,
        play_payload=generated.play_payload,
        solution_payload=generated.solution_payload,
        puzzle_metadata=generated.metadata,
        source="test",
    )
    db.add(puzzle)
    return puzzle


Base.metadata.create_all(engine)
with SessionLocal() as db:
    user = User(display_name="Print Player", display_name_normalized="print player",
                is_admin=True, is_active=True, session_version=1,
                password_hash=hash_password("Account-test-123"))
    outsider = User(display_name="Print Outsider", is_active=True, session_version=1)
    db.add_all([user, outsider]); db.flush()
    user_id = user.id

    color_type = get_puzzle_type("color")
    color = add_puzzle(db, "print-color", color_type.generator("", "easy", None, "print", {}), "color")
    region = color.print_payload["regions"][0]["id"]
    color_value = color.print_payload["palette"][0]["color"]
    db.add(PuzzleProgress(puzzle_id=color.id, user_id=user.id, progress_payload={"answers": {region: color_value}}))

    sudoku_type = get_puzzle_type("sudoku")
    sudoku = add_puzzle(db, "print-sudoku", sudoku_type.generator("", "easy", None, "print", {"grid_size": 4, "given_count": 4}), "sudoku")
    sudoku_id = sudoku.id
    editable = next(
        f"{x},{y}" for y, row in enumerate(sudoku.print_payload["grid"])
        for x, value in enumerate(row) if not value
    )
    db.add(PuzzleProgress(puzzle_id=sudoku.id, user_id=user.id, progress_payload={"answers": {editable: "4"}}))

    word_type = get_puzzle_type("word_search")
    word = add_puzzle(db, "print-word", word_type.manual_builder({
        "grid": "CAT\nXYZ\nQRS", "words": "CAT", "false_words": "", "near_misses": "",
        "auto_confirm": "yes", "seed": "print",
    }), "word_search")
    db.add(PuzzleProgress(puzzle_id=word.id, user_id=user.id, progress_payload={"found_words": ["CAT"]}))
    minesweeper_type = get_puzzle_type("minesweeper")
    add_puzzle(db, "print-digital", minesweeper_type.generator("", "easy", None, "print", {}), "minesweeper")
    group = GroupSolve(
        id="print-group", code="PRINTGROUP", puzzle_id=sudoku.id, host_id=user.id,
        state={"answers": {editable: "3"}, "_attribution": {"owners": {editable: {"user_id": user.id}}}},
        cell_versions={}, puzzle_states={}, expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db.add(group); db.flush()
    db.add(GroupMember(group_id=group.id, user_id=user.id, status="active", role="player"))
    db.commit()

    blank_response = render_puzzle_print_page(sudoku.id, request_for(sudoku.id), db, user, True)
    current_response = render_puzzle_print_page(sudoku.id, request_for(sudoku.id, mode="current"), db, user, True)
    blank = blank_response.body.decode()
    current = current_response.body.decode()
    assert not hasattr(current_response.context["puzzle"], "solution_payload")
    assert "Blank puzzle" in blank and "Current saved puzzle state" in current
    x, y = (int(part) for part in editable.split(","))
    cell_index = y * 4 + x
    cell_pattern = r'<span\s+class="[^"]*"\s+style="[^"]*"\s*>\s*(.*?)\s*</span>'
    blank_cells = re.findall(cell_pattern, blank, re.S)
    current_cells = re.findall(cell_pattern, current, re.S)
    assert blank_cells[cell_index].strip() == "" and current_cells[cell_index].strip() == "4"

    color_current = render_puzzle_print_page(color.id, request_for(color.id, mode="current"), db, user, False).body.decode()
    assert "color-print-fills" in color_current and color_value in color_current
    word_current = render_puzzle_print_page(word.id, request_for(word.id, mode="current"), db, user, False).body.decode()
    assert "print-found-word" in word_current and "Found" in word_current
    assert word_current.count("print-found-cell") == 3, word_current.count("print-found-cell")

    shared = render_puzzle_print_page(
        sudoku.id, request_for(sudoku.id, mode="current", group=group.id), db, user, False
    ).body.decode()
    shared_cells = re.findall(cell_pattern, shared, re.S)
    assert "Current shared Group Solve state" in shared and shared_cells[cell_index].strip() == "3"
    assert "_attribution" not in shared and "Print Player" not in shared

    color_progress = db.query(PuzzleProgress).filter_by(puzzle_id=color.id, user_id=user.id).one()
    completed_answers = {item["id"]: item["target"] for item in color.print_payload["regions"]}
    color_progress.progress_payload = {"answers": completed_answers}
    db.commit()
    completed_color = render_puzzle_print_page(
        color.id, request_for(color.id, mode="current"), db, user, False
    ).body.decode()
    assert completed_color.count('data-color-region="') == len(completed_answers)
    assert db.query(PuzzleProgress).filter_by(puzzle_id=color.id, user_id=user.id).one().progress_payload == {"answers": completed_answers}

    unsupported = type("UnsupportedPrint", (), {"supports_current_print": False})()
    try:
        printable_progress_state(color, unsupported, request_for(color.id, mode="current"), db, user)
    except Exception as error:
        assert getattr(error, "status_code", None) == 422
    else:
        raise AssertionError("Unsupported module silently accepted current-state printing")
    try:
        printable_progress_state(color, color_type, request_for(color.id, mode="solution"), db, user)
    except Exception as error:
        assert getattr(error, "status_code", None) == 422
    else:
        raise AssertionError("Invalid print mode was accepted")

    try:
        render_puzzle_print_page(sudoku.id, request_for(sudoku.id, mode="current", group=group.id), db, outsider, False)
    except Exception as error:
        assert getattr(error, "status_code", None) == 403
    else:
        raise AssertionError("Unjoined user printed shared Group Solve progress")
    assert puzzle_export_contract(replace(color_type, digital_only=True, image_exports=())) == []
    blank_print = puzzle_export_contract(replace(color_type, supports_current_print=False, image_exports=()))
    assert {option["format"] for option in blank_print} == {"print", "pdf"}
    assert all(option["variants"] == ["blank"] and not option["offline"] for option in blank_print)


base = "http://127.0.0.1:8798"
server = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8798"],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
try:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        for _ in range(100):
            try:
                if context.request.get(base + "/health").ok:
                    break
            except Exception:
                time.sleep(.1)
        else:
            raise RuntimeError("QA server did not start")
        login = context.request.post(base + "/login", form={
            "username": "Print Player", "password": "Account-test-123", "return_to": "/library",
        })
        assert login.ok, login.text()
        page = context.new_page(); puzzle_response = page.goto(base + f"/puzzles/{sudoku_id}")
        assert puzzle_response.ok and page.locator(".sudoku-play").count() == 1, (puzzle_response.status, page.url, page.locator("body").inner_text()[:500])
        page.locator(f'.sudoku-play input[data-key="{editable}"]').fill("2")
        export_link = page.get_by_role("link", name="Export", exact=True)
        assert export_link.get_attribute("data-puzzle-print-link") is not None
        assert page.locator("[data-export-variant]").count() == 0
        export_link.click()
        page.wait_for_url(f"**/puzzles/{sudoku_id}/print")
        page.evaluate("window.print = () => { window.printRequested = true; }")
        page.get_by_role("button", name="Print", exact=True).click()
        assert page.evaluate("window.printRequested")
        assert page.get_by_role("link", name="Download PDF").is_visible()
        with SessionLocal() as db:
            saved = db.query(PuzzleProgress).filter_by(puzzle_id=sudoku_id, user_id=user_id).one()
            assert saved.progress_payload["answers"][editable] == "2"
        page.locator('select[name="mode"]').select_option("current")
        page.locator('.print-size-form button[type="submit"]').click()
        page.wait_for_url("**mode=current**")
        assert page.locator(".print-sudoku-grid span").nth(cell_index).inner_text() == "2"
        pdf = context.request.get(base + f"/puzzles/{sudoku_id}/print.pdf?mode=current&size=a4")
        assert pdf.ok and pdf.headers["content-type"].startswith("application/pdf")
        assert pdf.body().startswith(b"%PDF-")
        assert page.goto(base + "/puzzles/print-digital").ok
        assert page.get_by_role("link", name="Export", exact=True).count() == 0
        assert page.get_by_role("button", name="Export", exact=True).count() == 0
        assert context.request.get(base + "/puzzles/print-digital/print").status == 404
        browser.close()
finally:
    server.terminate(); server.wait(timeout=15)

print("Blank, partial, completed, unsupported, saved/in-memory/shared current state, Color, Sudoku, Word Search, immutability, and print privacy checks passed.")
