"""Isolated play for visitors. No demo identity is accepted by account APIs."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import case, delete, exists, func, or_, select, update
from sqlalchemy.orm import Session, load_only
from starlette.concurrency import run_in_threadpool

from app.database import SessionLocal, get_db
from app.models import AppSetting, DemoSession, DemoStartWindow, Puzzle, PuzzleSeriesEntry
from app.permissions import audit, puzzle_is_published, puzzle_is_unlisted, require
from app.puzzles import PuzzleType
from app.schemas import PuzzlePlayAction, PuzzleProgressUpdate
from app.web_errors import WebFormError

router = APIRouter(include_in_schema=False)
SETTING = "demo_mode"
COOKIE_SLOT = "demo_session"
CSRF_SLOT = "demo_csrf"
HEADERS = {"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"}
MAX_PUZZLES = 40
MAX_REQUEST = 96 * 1024
MAX_STATE = 256 * 1024
# These installed modules already implement the standard solo play contract.
STANDARD_MODULES = {"maze", "minesweeper", "sudoku", "takuzu", "word_search"}
ACTIONS = {"patch", "check", "check_entry", "progressive_check", "flag", "reveal_cell", "reset"}


class Settings(BaseModel):
    enabled: bool = False
    puzzle_ids: list[str] = Field(default_factory=list, max_length=MAX_PUZZLES)
    ttl_minutes: int = Field(45, ge=5, le=1440)
    active_limit: int = Field(100, ge=1, le=1000)
    starts_per_minute: int = Field(5, ge=1, le=30)
    action_limit: int = Field(600, ge=20, le=2000)
    account_prompt: bool = True


def now() -> datetime:
    return datetime.now(timezone.utc)


def settings(db: Session) -> Settings:
    stored = db.get(AppSetting, SETTING)
    if stored:
        try:
            return Settings.model_validate_json(stored.value)
        except ValidationError:
            logging.getLogger(__name__).error("Invalid demo settings. Demo Mode is disabled.")
    return Settings()


def csrf_token(request: Request) -> str:
    return request.session.setdefault(CSRF_SLOT, secrets.token_urlsafe(32))


def require_csrf(request: Request, supplied: str) -> None:
    expected = request.session.get(CSRF_SLOT, "")
    if not expected or not supplied or not hmac.compare_digest(expected.encode(), supplied.encode()):
        raise WebFormError("Reload the page before changing the demo session.", status_code=403)


def compatible(module: PuzzleType) -> bool:
    return bool(module.supports_web_play and module.play_script
                and (module.supports_demo or module.slug in STANDARD_MODULES))


def supported_modules(db: Session) -> dict[str, PuzzleType]:
    from app import main

    return {
        module.slug: module for module in main.list_enabled_puzzle_types(db)
        if compatible(module)
        and main.template_exists(f"puzzle_types/{module.slug}.html")
    }


def available_statement(modules: dict):
    metadata = Puzzle.puzzle_metadata
    return (
        select(Puzzle)
        .where(
            Puzzle.puzzle_type.in_(modules.keys()),
            or_(Puzzle.access_password_hash.is_(None), Puzzle.access_password_hash == ""),
            Puzzle.archived_at.is_(None),
            or_(Puzzle.publish_at.is_(None), Puzzle.publish_at <= now()),
            func.coalesce(metadata["draft"].as_boolean(), False).is_(False),
            func.coalesce(metadata["hidden"].as_boolean(), False).is_(False),
            func.lower(func.coalesce(metadata["visibility"].as_string(), "public")) == "public",
            ~exists(select(PuzzleSeriesEntry.id).where(PuzzleSeriesEntry.puzzle_id == Puzzle.id)),
        )
        .options(load_only(
            Puzzle.id, Puzzle.title, Puzzle.puzzle_type, Puzzle.difficulty, Puzzle.play_version,
            Puzzle.revision_number, Puzzle.puzzle_metadata, Puzzle.publish_at, Puzzle.archived_at,
            Puzzle.access_password_hash,
        ))
    )


def public_sample(puzzle: Puzzle) -> bool:
    return (
        puzzle_is_published(puzzle) and not puzzle_is_unlisted(puzzle)
        and not puzzle.access_password_hash
        and str((puzzle.puzzle_metadata or {}).get("visibility", "public")).lower() == "public"
    )


def selected_puzzles(db: Session, config: Settings, modules: dict) -> list[Puzzle]:
    if not config.puzzle_ids:
        return []
    statement = available_statement(modules).where(Puzzle.id.in_(config.puzzle_ids))
    return [puzzle for puzzle in db.scalars(statement.order_by(Puzzle.puzzle_type, Puzzle.title, Puzzle.id))
            if public_sample(puzzle)]


def options(db: Session, config: Settings, query: str = "") -> list[Puzzle]:
    modules = supported_modules(db)
    if not modules:
        return []
    statement = available_statement(modules)
    if query:
        statement = statement.where(or_(Puzzle.title.icontains(query, autoescape=True), Puzzle.id == query))
    loaded = selected_puzzles(db, config, modules)
    found = db.scalars(statement.order_by(Puzzle.created_at.desc(), Puzzle.id).limit(100))
    return list({item.id: item for item in [*loaded, *found] if public_sample(item)}.values())


def save_settings(db: Session, user, config: Settings) -> None:
    from app import main

    previous = settings(db)
    config.puzzle_ids = list(dict.fromkeys(config.puzzle_ids))
    eligible = {puzzle.id for puzzle in selected_puzzles(db, config, supported_modules(db))}
    if config.enabled and eligible != set(config.puzzle_ids):
        raise ValueError("Choose only currently available public puzzles from compatible modules.")
    config.puzzle_ids = [puzzle_id for puzzle_id in config.puzzle_ids if puzzle_id in eligible]
    main.set_app_setting(db, SETTING, config.model_dump_json())
    db.flush()
    # Disabling revokes every outstanding cookie immediately. Other settings
    # apply on the next request. Existing sessions keep their original expiry.
    if not config.enabled:
        db.execute(delete(DemoSession))
    audit(db, user, "settings", "demo", "demo.settings_updated", previous.model_dump(), config.model_dump())


def key_for(request: Request) -> str | None:
    token = request.session.get(COOKIE_SLOT)
    return hashlib.sha256(token.encode()).hexdigest() if isinstance(token, str) else None


def visitor_only(request: Request, db: Session) -> None:
    from app import main, server_demo

    user = main.current_user(request, db)
    if request.headers.get("authorization") or (user and not server_demo.is_demo_account(user)):
        raise HTTPException(403, "Sign out of your account to use Demo Mode.")


def live_session(db: Session, request: Request) -> DemoSession | None:
    key = key_for(request)
    if not key:
        return None
    return db.scalar(select(DemoSession).where(DemoSession.key == key, DemoSession.expires_at > now()))


def cleanup(db: Session) -> None:
    cutoff = now()
    db.execute(delete(DemoSession).where(DemoSession.expires_at <= cutoff))
    db.execute(delete(DemoStartWindow).where(DemoStartWindow.ends_at <= cutoff))


def cleanup_expired() -> None:
    from app import server_demo

    with SessionLocal.begin() as db:
        cleanup(db)
    if server_demo.ENABLED:
        from app import server_demo_groups

        with SessionLocal.begin() as db:
            server_demo_groups.cleanup(db)


async def cleanup_loop() -> None:
    while True:
        try:
            await run_in_threadpool(cleanup_expired)
        except Exception:
            logging.getLogger(__name__).exception("Could not clean up expired demo data.")
        await asyncio.sleep(60)


def render(request: Request, template: str, **context):
    from app import main

    return main.templates.TemplateResponse(
        request, template, {"current_user": None, "hide_app_chrome": True, **context}, headers=HEADERS,
    )


def redirect(path: str = "/demo") -> RedirectResponse:
    return RedirectResponse(path, status_code=303, headers=HEADERS)


def enabled_settings(db: Session) -> Settings:
    from app import main

    config = settings(db)
    if not config.enabled or main.setup_pending(db):
        raise HTTPException(404, "Demo Mode is disabled.")
    return config


@router.get("/demo")
def library(request: Request, db: Session = Depends(get_db)):
    from app import main, server_demo

    if server_demo.ENABLED:
        return redirect("/library" if main.current_user(request, db) else "/login")
    visitor_only(request, db)
    config = enabled_settings(db)
    session = live_session(db, request)
    if not session:
        request.session.pop(COOKIE_SLOT, None)
    modules = supported_modules(db)
    puzzles = selected_puzzles(db, config, modules)
    return render(
        request, "demo.html", session=session, puzzles=puzzles,
        progress={item.id: saved_progress(session, item) for item in puzzles} if session else {},
        module_labels={slug: module.label for slug, module in modules.items()},
        csrf=csrf_token(request), config=config, register_available=main.public_registration_available(db),
    )


@router.post("/demo/start")
def start(request: Request, csrf: str = Form(""), db: Session = Depends(get_db)):
    from app import main

    visitor_only(request, db)
    require_csrf(request, csrf)
    enabled_settings(db)
    if live_session(db, request):
        return redirect()
    # Serialize admission and settings changes across workers. An UPDATE also
    # acquires the writer lock on SQLite, where SELECT FOR UPDATE is unavailable.
    db.execute(update(AppSetting).where(AppSetting.key == SETTING).values(value=AppSetting.value))
    db.expire_all()
    config = enabled_settings(db)
    if live_session(db, request):
        return redirect()
    if not selected_puzzles(db, config, supported_modules(db)):
        return redirect()
    cleanup(db)
    if (db.scalar(select(func.count()).select_from(DemoSession)) or 0) >= config.active_limit:
        raise WebFormError("The demo is full. Try again in a few minutes.", status_code=429)
    created = now()
    minute = int(created.timestamp() // 60)
    ends = datetime.fromtimestamp((minute + 1) * 60, tz=timezone.utc)
    host = request.client.host if request.client else "unknown"
    fingerprint = hmac.new(main.SESSION_SECRET.encode(), f"demo:{minute}:{host}".encode(), "sha256").hexdigest()
    for key, limit in ((fingerprint, config.starts_per_minute), (f"all:{minute}", max(60, config.active_limit * 4))):
        window = db.get(DemoStartWindow, key)
        if window and window.starts >= limit:
            raise HTTPException(429, "Too many demo sessions started. Try again in a minute.",
                                headers={"Retry-After": str(max(1, int((ends - created).total_seconds()) + 1))})
        if window:
            window.starts += 1
        else:
            db.add(DemoStartWindow(key=key, ends_at=ends, starts=1))
    token = secrets.token_urlsafe(32)
    db.add(DemoSession(
        key=hashlib.sha256(token.encode()).hexdigest(),
        run=secrets.token_hex(16), expires_at=created + timedelta(minutes=config.ttl_minutes),
        actions=0, burst_window=0, burst_actions=0, progress={},
    ))
    db.commit()
    request.session[COOKIE_SLOT] = token
    return redirect()


@router.post("/demo/reset")
def reset(request: Request, csrf: str = Form(""), db: Session = Depends(get_db)):
    from app import server_demo

    visitor_only(request, db)
    require_csrf(request, csrf)
    enabled_settings(db)
    db.execute(update(DemoSession).where(DemoSession.key == key_for(request), DemoSession.expires_at > now())
               .values(progress={}, run=secrets.token_hex(16)))
    db.commit()
    return redirect("/library" if server_demo.ENABLED else "/demo")


@router.post("/demo/exit")
def exit_demo(request: Request, csrf: str = Form(""), destination: str = Form(""), db: Session = Depends(get_db)):
    from app import main, server_demo

    require_csrf(request, csrf)
    if key := key_for(request):
        db.execute(delete(DemoSession).where(DemoSession.key == key))
        db.commit()
    request.session.pop(COOKIE_SLOT, None)
    request.session.pop(CSRF_SLOT, None)
    if server_demo.ENABLED:
        request.session.clear()
    return redirect("/register" if destination == "register" and main.public_registration_available(db) else "/login")


def demo_puzzle(db: Session, config: Settings, puzzle_id: str) -> tuple[Puzzle, PuzzleType]:
    if puzzle_id not in config.puzzle_ids:
        raise HTTPException(404, "This puzzle is unavailable in Demo Mode.")
    modules = supported_modules(db)
    puzzle = db.scalar(available_statement(modules).where(Puzzle.id == puzzle_id))
    if not puzzle or not public_sample(puzzle):
        raise HTTPException(404, "This puzzle is unavailable in Demo Mode.")
    return puzzle, modules[puzzle.puzzle_type]


def saved_progress(session: DemoSession, puzzle: Puzzle) -> dict:
    record = session.progress.get(puzzle.id, {})
    if record.get("version") != puzzle.play_version or record.get("revision") != puzzle.revision_number:
        return {}
    return record


@router.get("/demo/puzzles/{puzzle_id}")
def play(request: Request, puzzle_id: str, db: Session = Depends(get_db)):
    from app import main

    visitor_only(request, db)
    config = enabled_settings(db)
    session = live_session(db, request)
    if session is None:
        return redirect()
    puzzle, module = demo_puzzle(db, config, puzzle_id)
    record = saved_progress(session, puzzle)
    state = public_state(record.get("state", {}))
    # Templates get a presentation object and the same public payload used by solo play.
    view = SimpleNamespace(id=puzzle.id, title=puzzle.title, prompt=puzzle.prompt, puzzle_type=puzzle.puzzle_type)
    return render(
        request, "demo.html", session=session, puzzle=view, module=module,
        puzzle_template=f"puzzle_types/{module.slug}.html", play_payload=main.public_play_payload(puzzle),
        progress_payload=state, progress_answers=state.get("answers", {}),
        progress_found_words=state.get("found_words", []), group_id="", completed=record.get("completed", False),
        csrf=csrf_token(request), config=config, register_available=main.public_registration_available(db),
    )


async def bounded_payload(request: Request, schema):
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Demo actions must come from this site.")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Demo actions require JSON.")
    data = bytearray()
    async for part in request.stream():
        if len(data) + len(part) > MAX_REQUEST:
            raise HTTPException(413, "Demo move exceeds the size limit.")
        data.extend(part)
    try:
        return schema.model_validate_json(bytes(data))
    except ValidationError:
        raise HTTPException(422, "Invalid demo move.") from None


def public_state(state: dict) -> dict:
    return {key: value for key, value in state.items() if not key.startswith("_")}


def reserve_move(request, db, config, session, run):
    clock = now()
    burst = int(clock.timestamp() // 10)
    same_window = DemoSession.burst_window == burst
    changed = db.execute(
        update(DemoSession).execution_options(synchronize_session=False).where(
            DemoSession.key == session.key, DemoSession.run == run,
            DemoSession.expires_at > clock, DemoSession.actions < config.action_limit,
            or_(~same_window, DemoSession.burst_actions < 40),
        ).values(
            actions=DemoSession.actions + 1, burst_window=burst,
            burst_actions=case((same_window, DemoSession.burst_actions + 1), else_=1),
        )
    )
    if changed.rowcount != 1:
        db.expire_all()
        latest = live_session(db, request)
        if not latest or latest.run != run:
            raise HTTPException(409, "This demo has changed. Reload the puzzle.")
        if latest.actions >= config.action_limit:
            raise HTTPException(429, "This demo reached its move limit.")
        raise HTTPException(429, "Too many demo moves. Wait a moment and try again.", headers={"Retry-After": "10"})


def apply_move(request: Request, db: Session, puzzle_id: str, run: str, payload):
    visitor_only(request, db)
    config = enabled_settings(db)
    session = live_session(db, request)
    if not session:
        raise HTTPException(401, "Your demo expired. Return to the demo library to start again.")
    if not hmac.compare_digest(session.run.encode(), run.encode()):
        raise HTTPException(409, "This demo was reset. Reload the puzzle.")
    if isinstance(payload, PuzzlePlayAction) and payload.kind not in ACTIONS:
        raise HTTPException(403, "This action is unavailable in Demo Mode.")
    puzzle, module = demo_puzzle(db, config, puzzle_id)
    reserve_move(request, db, config, session, run)
    db.refresh(session)
    state = deepcopy(saved_progress(session, puzzle).get('state', {}))
    try:
        if isinstance(payload, PuzzleProgressUpdate):
            state = (
                module.progress_merger(payload, puzzle.solution_payload, state)
                if module.progress_merger else module.progress_normalizer(payload, puzzle.solution_payload)
            )
        elif not module.collaboration:
            raise HTTPException(422, "This module cannot check moves in Demo Mode.")
        else:
            if payload.changes:
                state = module.collaboration(
                    state, {"kind": "patch", "changes": payload.changes, "target": "", "_actor": 0},
                    puzzle.solution_payload,
                )
            if payload.kind != "patch":
                state = module.collaboration(
                    state, {"kind": payload.kind, "changes": {}, "target": payload.target, "_actor": 0},
                    puzzle.solution_payload,
                )
        found, expected = module.progress_counter(state, puzzle.solution_payload)
    except ValueError:
        db.commit()  # A rejected module operation still consumes a move.
        raise HTTPException(422, "This module rejected the demo move.") from None
    completed = expected > 0 and found >= expected
    progress = {**session.progress, puzzle.id: {
        "version": puzzle.play_version, "revision": puzzle.revision_number,
        "state": state, "completed": completed,
    }}
    progress = {key: value for key, value in progress.items() if key in config.puzzle_ids}
    if len(json.dumps(progress, ensure_ascii=False).encode()) > MAX_STATE:
        db.commit()
        raise HTTPException(413, "The demo reached its progress storage limit.")
    session.progress = progress
    db.commit()
    return JSONResponse({**public_state(state), "complete": completed}, headers=HEADERS)


@router.post("/api/demo/puzzles/{puzzle_id}/progress")
async def progress(request: Request, puzzle_id: str, run: str, db: Session = Depends(get_db)):
    payload = await bounded_payload(request, PuzzleProgressUpdate)
    return await run_in_threadpool(apply_move, request, db, puzzle_id, run, payload)


@router.post("/api/demo/puzzles/{puzzle_id}/actions")
async def actions(request: Request, puzzle_id: str, run: str, db: Session = Depends(get_db)):
    payload = await bounded_payload(request, PuzzlePlayAction)
    return await run_in_threadpool(apply_move, request, db, puzzle_id, run, payload)


def settings_page(request: Request, db: Session, user, query: str = "", error: str = ""):
    from app import main

    config = settings(db)
    return main.templates.TemplateResponse(
        request, "demo_settings.html", {
            "current_user": user, "config": config, "puzzles": options(db, config, query),
            "query": query, "error": error, "csrf": csrf_token(request),
            "message": "Demo settings saved." if request.query_params.get("saved") else "",
        },
        status_code=422 if error else 200, headers=HEADERS,
    )


@router.get("/admin/settings/demo")
def view_settings(request: Request, q: str = "", db: Session = Depends(get_db)):
    from app import main

    user = main.require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require(user, "settings.manage")
    return settings_page(request, db, user, q.strip()[:100])


@router.post("/admin/settings/demo")
def update_settings(
    request: Request, csrf: str = Form(""), enabled: bool = Form(False),
    puzzle_ids: list[str] = Form(default=[]), ttl_minutes: int = Form(45),
    active_limit: int = Form(100), starts_per_minute: int = Form(5), action_limit: int = Form(600),
    account_prompt: bool = Form(False), db: Session = Depends(get_db),
):
    from app import main

    user = main.require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require(user, "settings.manage")
    require_csrf(request, csrf)
    try:
        config = Settings(
            enabled=enabled, puzzle_ids=puzzle_ids, ttl_minutes=ttl_minutes, active_limit=active_limit,
            starts_per_minute=starts_per_minute, action_limit=action_limit, account_prompt=account_prompt,
        )
        save_settings(db, user, config)
        db.commit()
    except ValidationError:
        return settings_page(request, db, user, error="Check the puzzle selection and limits.")
    except ValueError as error:
        return settings_page(request, db, user, error=str(error))
    return redirect("/admin/settings/demo?saved=1")
