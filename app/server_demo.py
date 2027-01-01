"""Runtime isolation and reproducible content for a dedicated public demo."""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

from sqlalchemy import inspect, text
from starlette.responses import PlainTextResponse

ENABLED = os.getenv("PUZZARY_SERVER_DEMO_MODE", "").strip().lower() == "true"
MODULES = ("maze", "sudoku", "minesweeper")
MARKER = "puzzary_server_demo_identity"
PUBLIC_GET = {
    "/", "/login", "/demo", "/demo/tour", "/health", "/robots.txt",
    "/library", "/generate", "/groups", "/admin/puzzles", "/api/groups/lobby", "/api/admin/tags",
}
PUBLIC_POST = {"/demo/reset", "/demo/exit", "/demo/sign-in", "/demo/groups"}
BOARD = re.compile(r"/(?:demo/puzzles/[a-zA-Z0-9_-]{1,80}|puzzles/[a-zA-Z0-9_-]{1,80}(?:/thumbnail)?)")
MOVE = re.compile(r"/api/demo/puzzles/[a-zA-Z0-9_-]{1,80}/(progress|actions)")
STATIC = re.compile(r"/(?:static/|plugins/(?:" + "|".join(MODULES) + r")/static/)[a-zA-Z0-9_./-]+")


ACCOUNT_SOURCE = "server_demo"
ROOM_ID = "demo-moderation-room"
LIVE_ROOM = r"demo-live-[0-9a-f]{16}"
LIVE_PAGE = re.compile(rf"/groups/({LIVE_ROOM})")
LIVE_API = re.compile(rf"/api/groups/({LIVE_ROOM})")
LIVE_WRITE = re.compile(rf"/api/groups/({LIVE_ROOM})/(actions|presence)")
LIVE_SOCKET = re.compile(rf"/api/groups/({LIVE_ROOM})/presence/ws")
ROLE_SPECS = {
    "publisher": ("Publisher", "Explore the real Generate and puzzle management screens.", "/generate",
                  {"puzzles.generate", "puzzles.create", "puzzles.drafts.own", "puzzles.edit.own",
                   "puzzles.publish.own", "puzzles.schedule.own", "puzzles.metadata.own"}),
    "player": ("Player", "Play on your own or invite friends to solve a puzzle together.", "/library",
               {"groups.join"}),
    "guest": ("Guest", "Play a sample puzzle with the demo's limited guest account.", "/library", set()),
    "moderator": ("Moderator", "Review a real Group Solve room and its moderation controls.", f"/groups/{ROOM_ID}",
                  {"groups.join", "groups.host", "groups.moderate"}),
}


def is_demo_account(user) -> bool:
    return bool(ENABLED and user and user.registration_source == ACCOUNT_SOURCE and not user.is_admin)


def is_live_room(room_id: str) -> bool:
    return ENABLED and re.fullmatch(LIVE_ROOM, room_id) is not None


def seed_accounts(db, ids):
    from datetime import datetime, timezone

    from sqlalchemy import select

    from app.models import GroupMember, GroupSolve, PermissionRole, Puzzle, User

    accounts = {}
    for key, (label, description, _target, permissions) in ROLE_SPECS.items():
        role = db.scalar(select(PermissionRole).where(PermissionRole.name == f"Demo {label}"))
        if role is None:
            role = PermissionRole(name=f"Demo {label}", description=description)
            db.add(role)
        role.permissions = sorted({"library.view", "puzzles.play"} | permissions)
        name = f"Demo {label}"
        user = db.scalar(select(User).where(User.display_name == name))
        if user is None:
            user = User(
                display_name=name, display_name_normalized=name.lower(),
                registration_source=ACCOUNT_SOURCE, is_active=True,
                is_admin=False, permissions_initialized=True,
            )
            db.add(user)
        if (not is_demo_account(user) or not user.is_active or user.password_hash
                or user.api_token_hash or user.permission_overrides):
            raise RuntimeError("The dedicated demo role account is not safe for public sign-in.")
        user.roles = [role]
        accounts[key] = user

    db.flush()
    if db.get(GroupSolve, ROOM_ID) is None:
        puzzle = db.get(Puzzle, ids[0])
        room = GroupSolve(
            id=ROOM_ID, code="DEMO-ROOM", puzzle_id=puzzle.id, revision_number=puzzle.revision_number,
            host_id=accounts["moderator"].id, public_lobby=True, edits_paused=True, join_locked=True,
            expires_at=datetime(2100, 1, 1, tzinfo=timezone.utc),
        )
        room.members = [
            GroupMember(user_id=user.id, role="spectator" if key == "guest" else "player")
            for key, user in accounts.items()
        ]
        db.add(room)
    for puzzle_id in ids:
        db.get(Puzzle, puzzle_id).created_by_id = accounts["publisher"].id


def sign_in(request, db, role, csrf):
    from sqlalchemy import select
    from starlette.exceptions import HTTPException
    from starlette.responses import RedirectResponse

    from app import demo_mode
    from app.models import User

    demo_mode.require_csrf(request, csrf)
    spec = ROLE_SPECS.get(role)
    if not spec:
        raise HTTPException(404, "This demo role does not exist.")
    label, _description, target, _permissions = spec
    user = db.scalar(select(User).where(User.display_name == f"Demo {label}"))
    if not is_demo_account(user) or not user.is_active:
        raise HTTPException(503, "This demo account is unavailable.")
    demo_mode.start(request, csrf, db)
    if demo_mode.live_session(db, request) is None:
        raise HTTPException(503, "The demo session could not be started.")
    key = request.session[demo_mode.COOKIE_SLOT]
    request.session.clear()
    request.session.update({
        demo_mode.COOKIE_SLOT: key, "user_id": user.id,
        "session_version": user.session_version or 1,
    })
    return RedirectResponse(target, status_code=303, headers=demo_mode.HEADERS)


def group_puzzles(db):
    from app import demo_mode

    if not ENABLED:
        return []
    modules = {slug: module for slug, module in demo_mode.supported_modules(db).items() if module.collaboration}
    return demo_mode.selected_puzzles(db, demo_mode.settings(db), modules)


def login_context(request, user, db):
    from app import demo_mode

    return {
        "current_user": user, "hide_app_chrome": True, "roles": ROLE_SPECS,
        "demo_csrf": demo_mode.csrf_token(request),
        "demo_group_puzzles": group_puzzles(db),
    }


def check_storage(engine, *, prepare=False) -> set[str]:
    """Bind an explicitly marked disposable volume to an empty PostgreSQL database."""
    marker_path = Path(os.getenv("UPLOAD_DIR", "/data/uploads")).resolve().parent / ".puzzary-server-demo"
    with engine.begin() as conn:
        tables = set(inspect(conn).get_table_names())
        if not ENABLED:
            if MARKER in tables or marker_path.exists():
                raise RuntimeError("Demo storage requires PUZZARY_SERVER_DEMO_MODE=true.")
            return tables

        identity = os.getenv("PUZZARY_SERVER_DEMO_ID", "")
        if not re.fullmatch(r"[0-9a-f]{32}", identity) or engine.dialect.name != "postgresql":
            raise RuntimeError("Demo mode requires PostgreSQL and an explicit demo storage identity.")
        if marker_path.is_symlink() or not marker_path.is_file() or marker_path.read_text().strip() != identity:
            raise RuntimeError("Demo data volume identity is missing or incorrect.")
        if MARKER not in tables:
            if tables or not prepare or set(marker_path.parent.iterdir()) != {marker_path}:
                raise RuntimeError("Demo mode can initialize only an empty database and a dedicated data volume.")
            conn.execute(text(f"CREATE TABLE {MARKER} (identity varchar(32) PRIMARY KEY)"))
            conn.execute(text(f"INSERT INTO {MARKER} VALUES (:id)"), {"id": identity})
        elif conn.execute(text(f"SELECT identity FROM {MARKER}")).scalars().all() != [identity]:
            raise RuntimeError("Demo database and data volume identities do not match.")
        if os.getenv("PUZZARY_PLUGIN_GITHUB_TOKEN") or os.getenv("PUZZARY_CORE_UPDATE_REQUESTS"):
            raise RuntimeError("Remove deployment credentials and host updater mounts from the demo.")
        return tables - {MARKER}


def allows(method: str, path: str) -> bool:
    if method in {"GET", "HEAD"}:
        return path in PUBLIC_GET or path in {f"/groups/{ROOM_ID}", f"/api/groups/{ROOM_ID}"} or (
            bool(BOARD.fullmatch(path) or LIVE_PAGE.fullmatch(path) or LIVE_API.fullmatch(path))
        ) or (
            bool(STATIC.fullmatch(path)) and not {".", ".."}.intersection(path.split("/"))
        )
    return method == "POST" and (path in PUBLIC_POST or bool(
        MOVE.fullmatch(path) or LIVE_PAGE.fullmatch(path) or LIVE_WRITE.fullmatch(path)
    ))


class VisitorBoundary:
    """Default-deny any route outside the demo surface, including plugin and WebSocket routes."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket" and not LIVE_SOCKET.fullmatch(scope["path"]):
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] == "http" and not allows(scope["method"], scope["path"]):
            await PlainTextResponse("Not found", status_code=404, headers={"Cache-Control": "no-store"})(
                scope, receive, send
            )
            return
        await self.app(scope, receive, send)


def start(app, engine, session_factory):
    """Seed limited real accounts and puzzles, without operator credentials or integrations."""
    from app import demo_mode, main
    from app.schemas import PuzzleGenerateRequest
    from app.puzzles import list_puzzle_types

    check_storage(engine)
    installed = {module.slug for module in list_puzzle_types()}
    if installed != set(MODULES):
        raise RuntimeError("Install only the pinned Maze, Sudoku, and Minesweeper demo modules.")
    with session_factory.begin() as db:
        if not main.app_setting(db, "server_demo_seeded"):
            ids = []
            for slug in MODULES:
                for difficulty in ("easy", "medium"):
                    payload = PuzzleGenerateRequest(
                        puzzle_type=slug, difficulty=difficulty, seed=f"puzzary-demo-{slug}-{difficulty}",
                        offline_allowed=False,
                    )
                    puzzle = main.create_puzzle_record(payload, db)
                    puzzle.title = f"{main.get_puzzle_type(slug).label} - {difficulty.title()}"
                    puzzle.auto_archive_at = None
                    ids.append(puzzle.id)
            config = demo_mode.Settings(
                enabled=True, puzzle_ids=ids, active_limit=12, starts_per_minute=4, account_prompt=False,
            )
            if len(demo_mode.selected_puzzles(db, config, demo_mode.supported_modules(db))) != len(ids):
                raise RuntimeError("The installed demo modules could not render the sample library.")
            main.set_app_setting(db, demo_mode.SETTING, config.model_dump_json())
            main.set_app_setting(db, main.SETUP_STATUS_KEY, "complete")
            main.set_app_setting(db, "instance_name", "Puzzary Demo")
            main.set_app_setting(db, "server_demo_seeded", "1")
    with session_factory.begin() as db:
        seed_accounts(db, demo_mode.settings(db).puzzle_ids)
    app.state.demo_cleanup_task = asyncio.create_task(demo_mode.cleanup_loop())
