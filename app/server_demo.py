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
PUBLIC_GET = {"/", "/demo", "/demo/tour", "/health", "/robots.txt"}
PUBLIC_POST = {"/demo/start", "/demo/reset", "/demo/exit"}
BOARD = re.compile(r"/demo/puzzles/[a-zA-Z0-9_-]{1,80}")
MOVE = re.compile(r"/api/demo/puzzles/[a-zA-Z0-9_-]{1,80}/(progress|actions)")
STATIC = re.compile(r"/(?:static/|plugins/(?:" + "|".join(MODULES) + r")/static/)[a-zA-Z0-9_./-]+")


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
        return path in PUBLIC_GET or bool(BOARD.fullmatch(path)) or (
            bool(STATIC.fullmatch(path)) and not {".", ".."}.intersection(path.split("/"))
        )
    return method == "POST" and (path in PUBLIC_POST or bool(MOVE.fullmatch(path)))


class VisitorBoundary:
    """Default-deny any route outside the demo surface, including plugin and WebSocket routes."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] == "http" and not allows(scope["method"], scope["path"]):
            await PlainTextResponse("Not found", status_code=404, headers={"Cache-Control": "no-store"})(
                scope, receive, send
            )
            return
        await self.app(scope, receive, send)


def start(app, engine, session_factory):
    """Seed using installed modules, without provisioning operator accounts or background integrations."""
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
    app.state.demo_cleanup_task = asyncio.create_task(demo_mode.cleanup_loop())
