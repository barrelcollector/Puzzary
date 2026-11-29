"""Deterministic multi-viewport screenshots, layout checks, and visual diffs."""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image, ImageChops, ImageEnhance
from playwright.sync_api import Page, sync_playwright

from qa_runtime import qa_directory


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "scripts" / "visual_matrix.json"
BASELINE_PLATFORM = platform.system().lower()
BASELINE_ROOT = ROOT / "tests" / "visual-baselines" / BASELINE_PLATFORM
QA_ROOT = qa_directory("visual-matrix")
DATABASE_PATH = QA_ROOT / "visual.sqlite"
OUTPUT_ROOT = Path(os.environ.get("PUZZARY_VISUAL_OUTPUT", QA_ROOT / "artifacts")).resolve()
CURRENT_ROOT = OUTPUT_ROOT / "current"
DIFF_ROOT = OUTPUT_ROOT / "diffs"
REPORT_ROOT = OUTPUT_ROOT / "reports"
BASE = os.environ.get("PUZZARY_VISUAL_BASE_URL", "http://127.0.0.1:8823").rstrip("/")
ADMIN_PASSWORD = "Visual-regression-admin-2026!"

os.environ.update({
    "DATABASE_URL": f"sqlite:///{DATABASE_PATH.as_posix()}",
    "SESSION_SECRET": "isolated-visual-regression-secret",
    "UPLOAD_DIR": str(QA_ROOT / "uploads"),
    "APP_BASE_URL": BASE,
    "PUZZARY_TIMEZONE": "UTC",
})

from sqlalchemy import select  # noqa: E402

from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import hash_password, set_app_setting  # noqa: E402
from app.models import PermissionRole, PuzzleSeries, PuzzleSeriesEntry, User  # noqa: E402
from app.permissions import initialize_permissions  # noqa: E402


STABILITY_CSS = """
*, *::before, *::after {
  animation-duration: 0s !important;
  animation-delay: 0s !important;
  caret-color: transparent !important;
  scroll-behavior: auto !important;
  transition-duration: 0s !important;
  transition-delay: 0s !important;
}
"""


def selected_items(config: dict, mode: str) -> tuple[list[dict], list[dict]]:
    if mode == "full":
        return config["viewports"], config["cases"]
    viewports = [item for item in config["viewports"] if item.get("tier") == "smoke"]
    cases = [item for item in config["cases"] if item.get("tier") == "smoke"]
    return viewports, cases


def reset_artifact_directories() -> None:
    output = OUTPUT_ROOT.resolve()
    forbidden = {Path(output.anchor).resolve(), Path.home().resolve(), ROOT.resolve()}
    if output in forbidden:
        raise ValueError(f"Refusing to use broad visual artifact directory: {output}")
    output.mkdir(parents=True, exist_ok=True)
    for directory in (CURRENT_ROOT, DIFF_ROOT, REPORT_ROOT):
        resolved = directory.resolve()
        if output not in resolved.parents:
            raise ValueError(f"Visual artifact directory escapes the selected output root: {resolved}")
        shutil.rmtree(resolved, ignore_errors=True)
        resolved.mkdir(parents=True)


def seed_database() -> None:
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        initialize_permissions(db)
        admin_role = db.scalar(select(PermissionRole).where(PermissionRole.name == "Admin"))
        admin = User(
            display_name="Visual Admin",
            display_name_normalized="visual admin",
            password_hash=hash_password(ADMIN_PASSWORD),
            is_admin=True,
            is_active=True,
            permissions_initialized=True,
            permission_overrides={},
            roles=[admin_role] if admin_role else [],
        )
        db.add(admin)
        set_app_setting(db, "setup_status", "complete")
        set_app_setting(db, "setup_step", "complete")
        set_app_setting(db, "instance_name", "Puzzary Visual QA")
        set_app_setting(db, "instance_timezone", "UTC")
        db.commit()


def wait_for_server(request) -> None:
    for _ in range(120):
        try:
            if request.get(BASE + "/health").ok:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("Visual regression QA server did not start")


def prepare_fixture(request) -> dict[str, str]:
    login = request.post(
        BASE + "/login",
        form={"username": "Visual Admin", "password": ADMIN_PASSWORD},
        max_redirects=0,
    )
    assert login.status == 303, login.text()
    generated = request.post(BASE + "/api/puzzles/generate", data={
        "puzzle_type": "maze",
        "difficulty": "easy",
        "seed": "visual-regression-maze-v1",
        "generation_options": {"width": 10, "height": 10},
    })
    assert generated.ok, generated.text()
    puzzle_id = generated.json()["id"]
    minesweeper = request.post(BASE + "/api/puzzles/generate", data={
        "puzzle_type": "minesweeper",
        "difficulty": "easy",
        "seed": "visual-regression-minesweeper-v1",
        "generation_options": {
            "width": 9,
            "height": 9,
            "mine_count": 10,
            "open_connected_safe_spaces": "yes",
        },
    })
    assert minesweeper.ok, minesweeper.text()
    minesweeper_id = minesweeper.json()["id"]
    series_id = "visual-series"
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.display_name == "Visual Admin"))
        db.add(PuzzleSeries(
            id=series_id,
            title="Visual Regression Series",
            description="A stable series fixture used to verify responsive layouts.",
            require_previous=False,
            group_progression="shared",
            created_by_id=admin.id,
        ))
        db.add(PuzzleSeriesEntry(series_id=series_id, puzzle_id=puzzle_id, position=1))
        db.commit()
    return {"puzzle_id": puzzle_id, "minesweeper_id": minesweeper_id, "series_id": series_id}


def layout_audit(page: Page) -> dict:
    return page.evaluate("""
    () => {
      const viewportWidth = document.documentElement.clientWidth;
      const offenders = [];
      const scrollContainer = (node) => {
        for (let parent = node.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
          const style = getComputedStyle(parent);
          if (/(auto|scroll)/.test(style.overflowX) && parent.scrollWidth > parent.clientWidth + 1) return true;
        }
        return false;
      };
      for (const node of document.querySelectorAll('a, button, input, select, textarea, summary, [role="button"]')) {
        const style = getComputedStyle(node);
        const rect = node.getBoundingClientRect();
        if (style.display === 'none' || style.visibility === 'hidden' || rect.width === 0 || rect.height === 0) continue;
        if ((rect.left < -2 || rect.right > viewportWidth + 2) && !scrollContainer(node)) {
          offenders.push({tag: node.tagName, text: (node.innerText || node.getAttribute('aria-label') || node.name || '').trim().slice(0, 80), left: rect.left, right: rect.right});
        }
      }
      return {
        viewport_width: viewportWidth,
        viewport_height: window.innerHeight,
        document_width: document.documentElement.scrollWidth,
        document_height: document.documentElement.scrollHeight,
        horizontal_overflow: document.documentElement.scrollWidth > viewportWidth + 1,
        clipped_controls: offenders.slice(0, 20),
        play_area_top: document.querySelector('[data-puzzle-play-area]')?.getBoundingClientRect().top ?? null,
        play_area_visible: (() => {
          const area = document.querySelector('[data-puzzle-play-area]');
          if (!area) return null;
          const rect = area.getBoundingClientRect();
          return rect.top < window.innerHeight && rect.bottom > 0;
        })(),
      };
    }
    """)


def compare_images(current: Path, baseline: Path, diff_path: Path, threshold: int) -> float:
    with Image.open(current).convert("RGB") as actual, Image.open(baseline).convert("RGB") as expected:
        if actual.size != expected.size:
            return 1.0
        difference = ImageChops.difference(actual, expected)
        changed = sum(1 for pixel in difference.get_flattened_data() if max(pixel) > threshold)
        ratio = changed / (actual.width * actual.height)
        if ratio:
            diff_path.parent.mkdir(parents=True, exist_ok=True)
            ImageEnhance.Contrast(difference).enhance(4).save(diff_path)
        return ratio


def capture_case(page: Page, case: dict, viewport: dict, values: dict[str, str], destination: Path) -> dict:
    path = case["path"].format(**values)
    response = page.goto(BASE + path, wait_until="domcontentloaded")
    assert response is not None and response.ok, f"{case['name']} returned {response.status if response else 'no response'}"
    def stabilize() -> None:
        page.add_style_tag(content=STABILITY_CSS)
        if viewport.get("text_scale"):
            page.add_style_tag(content=f"html {{ font-size: {float(viewport['text_scale']) * 100:.0f}% !important; }}")

    stabilize()
    page.evaluate("document.fonts && document.fonts.ready")
    page.wait_for_timeout(100)
    if case.get("action") == "open_navigation":
        toggle = page.locator("[data-navigation-toggle]")
        assert toggle.is_visible(), "responsive navigation toggle is not visible"
        toggle.click()
        assert toggle.get_attribute("aria-expanded") == "true"
    elif case.get("action") == "enable_focus":
        secondary_toggle = page.locator("[data-puzzle-secondary-toggle]")
        secondary_content = page.locator("[data-puzzle-secondary] [data-puzzle-secondary-content]")
        assert secondary_toggle.is_visible(), "secondary puzzle controls toggle is not visible"
        assert secondary_toggle.get_attribute("aria-expanded") == "false"
        assert not secondary_content.is_visible(), "secondary puzzle controls should start collapsed"
        secondary_toggle.click()
        assert secondary_toggle.get_attribute("aria-expanded") == "true"
        assert secondary_content.is_visible(), "secondary puzzle controls did not expand"
        secondary_toggle.click()
        assert secondary_toggle.get_attribute("aria-expanded") == "false"
        assert not secondary_content.is_visible(), "secondary puzzle controls did not collapse"
        toggle = page.locator("[data-puzzle-focus-toggle]")
        assert toggle.is_visible(), "Focus Mode toggle is not visible"
        assert toggle.get_attribute("aria-pressed") == "false"
        toggle.click()
        assert toggle.get_attribute("aria-pressed") == "true"
        assert page.locator("body.puzzle-focus-mode").count() == 1
        assert page.locator("[data-puzzle-play-area]").is_visible()
        assert page.locator("[data-puzzle-hints]").is_visible(), "hints are not available in Focus Mode"
        assert page.locator("[data-puzzle-reset]").is_visible(), "reset is not available in Focus Mode"
        assert not page.locator("[data-puzzle-upload-work]").is_visible(), "optional upload UI remains in Focus Mode"
        response = page.reload(wait_until="domcontentloaded")
        assert response is not None and response.ok
        stabilize()
        page.wait_for_timeout(100)
        toggle = page.locator("[data-puzzle-focus-toggle]")
        assert toggle.get_attribute("aria-pressed") == "true", "Focus Mode preference was not restored"
        assert page.locator("body.puzzle-focus-mode").count() == 1
        assert page.locator("[data-puzzle-hints]").is_visible()
        assert page.locator("[data-puzzle-reset]").is_visible()
        toggle.click()
        assert toggle.get_attribute("aria-pressed") == "false"
        assert page.locator("body.puzzle-focus-mode").count() == 0
        response = page.reload(wait_until="domcontentloaded")
        assert response is not None and response.ok
        stabilize()
        page.wait_for_timeout(100)
        toggle = page.locator("[data-puzzle-focus-toggle]")
        assert toggle.get_attribute("aria-pressed") == "false", "exiting Focus Mode was not persisted"
        toggle.click()
        assert toggle.get_attribute("aria-pressed") == "true"
        assert page.locator("body.puzzle-focus-mode").count() == 1
    audit = layout_audit(page)
    page.screenshot(path=str(destination), full_page=False, animations="disabled")
    return {"path": path, **audit}


def run(mode: str, update_baselines: bool, case_filter: set[str], viewport_filter: set[str]) -> None:
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    assert config["schema"] == 1
    assert any(item["name"] == "iphone-duo" for item in config.get("pending_devices", []))
    viewports, cases = selected_items(config, mode)
    if viewport_filter:
        viewports = [item for item in viewports if item["name"] in viewport_filter]
    if case_filter:
        cases = [item for item in cases if item["name"] in case_filter]
    if not viewports or not cases:
        raise ValueError("The selected case or viewport is not part of this matrix mode")
    reset_artifact_directories()
    seed_database()
    server_log = (REPORT_ROOT / "server.log").open("w", encoding="utf-8")
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", BASE.rsplit(":", 1)[-1]],
        cwd=ROOT,
        stdout=server_log,
        stderr=subprocess.STDOUT,
    )
    failures: list[str] = []
    records: list[dict] = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            bootstrap = playwright.request.new_context()
            wait_for_server(bootstrap)
            values = prepare_fixture(bootstrap)
            bootstrap.dispose()
            for viewport in viewports:
                mobile = bool(viewport.get("mobile"))
                context_options = {
                    "viewport": {"width": viewport["width"], "height": viewport["height"]},
                    "device_scale_factor": 1,
                    "has_touch": bool(viewport.get("touch")),
                    "is_mobile": mobile,
                    "locale": "en-US",
                    "timezone_id": "UTC",
                    "color_scheme": "light",
                    "reduced_motion": "reduce",
                    "service_workers": "block",
                }
                authenticated = browser.new_context(**context_options)
                anonymous = browser.new_context(**context_options)
                authenticated.add_init_script("""
                  const StableDate = Date;
                  const fixed = new StableDate('2026-01-15T12:00:00Z').valueOf();
                  Date = class extends StableDate { constructor(...args) { super(...(args.length ? args : [fixed])); } static now() { return fixed; } };
                """)
                login = authenticated.request.post(
                    BASE + "/login",
                    form={"username": "Visual Admin", "password": ADMIN_PASSWORD},
                    max_redirects=0,
                )
                assert login.status == 303
                for case in cases:
                    if case.get("mobile_only") and not (mobile or viewport["width"] <= 844):
                        continue
                    context = authenticated if case["auth"] else anonymous
                    page = context.new_page()
                    errors: list[str] = []
                    page.on("pageerror", lambda error, target=errors: target.append(str(error)))
                    key = f"{case['name']}--{viewport['name']}"
                    current = CURRENT_ROOT / f"{key}.png"
                    try:
                        audit = capture_case(page, case, viewport, values, current)
                        record = {"case": case["name"], "viewport": viewport, "screenshot": str(current.relative_to(OUTPUT_ROOT)), **audit}
                        if errors:
                            failures.append(f"{key}: page errors: {errors}")
                        if audit["horizontal_overflow"]:
                            failures.append(f"{key}: horizontal document overflow ({audit['document_width']} > {audit['viewport_width']})")
                        if audit["clipped_controls"]:
                            failures.append(f"{key}: controls extend outside the viewport: {audit['clipped_controls']}")
                        if case["name"].startswith("puzzle-") and mobile:
                            play_limit = min(360, viewport["height"] * 0.75)
                            if audit["play_area_top"] is None or audit["play_area_top"] > play_limit:
                                failures.append(
                                    f"{key}: play area begins at {audit['play_area_top']}px; expected at or above {play_limit:.0f}px"
                                )
                        if case.get("baseline") and viewport["name"] in config["baseline_viewports"]:
                            baseline = BASELINE_ROOT / f"{key}.png"
                            if update_baselines:
                                baseline.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(current, baseline)
                                record["baseline"] = "updated"
                            elif not baseline.is_file():
                                failures.append(f"{key}: approved baseline is missing; run with --update-baselines and review it")
                                record["baseline"] = "missing"
                            else:
                                ratio = compare_images(current, baseline, DIFF_ROOT / f"{key}.png", config["pixel_threshold"])
                                record["changed_ratio"] = ratio
                                record["baseline"] = "passed" if ratio <= config["max_changed_ratio"] else "failed"
                                if ratio > config["max_changed_ratio"]:
                                    failures.append(f"{key}: visual difference {ratio:.2%} exceeds {config['max_changed_ratio']:.2%}")
                        records.append(record)
                    except Exception as error:
                        failures.append(f"{key}: {error}")
                    finally:
                        page.close()
                authenticated.close()
                anonymous.close()
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
        server_log.close()

    report = {
        "mode": mode,
        "config": str(CONFIG_PATH.relative_to(ROOT)),
        "viewport_count": len(viewports),
        "case_count": len(cases),
        "capture_count": len(records),
        "pending_devices": config.get("pending_devices", []),
        "failures": failures,
        "captures": records,
    }
    (REPORT_ROOT / "visual-matrix.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if failures:
        raise AssertionError("Visual matrix failed:\n- " + "\n- ".join(failures))
    print(f"PASS: {len(records)} {mode} visual captures passed overflow, clipping, browser-error, and approved-baseline checks.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--update-baselines", action="store_true", help="Replace approved baseline images with the current captures for review.")
    parser.add_argument("--case", action="append", default=[], help="Run only the named configured case; may be repeated.")
    parser.add_argument("--viewport", action="append", default=[], help="Run only the named configured viewport; may be repeated.")
    arguments = parser.parse_args()
    run(arguments.mode, arguments.update_baselines, set(arguments.case), set(arguments.viewport))


if __name__ == "__main__":
    main()
