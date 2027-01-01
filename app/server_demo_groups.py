"""Temporary invite-only Group Solve rooms on the dedicated public demo."""
from datetime import timedelta
import hashlib
import secrets
from types import SimpleNamespace

from sqlalchemy import func, select
from starlette.exceptions import HTTPException
from starlette.responses import RedirectResponse

from app import demo_mode, groups, server_demo
from app.models import AppSetting, GroupMember, GroupSolve, Puzzle, User
from app.puzzles import get_puzzle_type

ROOM_LIMIT = 12
PLAYER_LIMIT = 6
LIVE_ACTIONS = {"patch", "check", "undo", "redo"}
MINESWEEPER_ACTIONS = {"flag", "reveal_cell", "hint"}


def allows_action(puzzle_type, state, kind):
    if kind in LIVE_ACTIONS:
        return True
    return puzzle_type == "minesweeper" and (
        kind in MINESWEEPER_ACTIONS or (kind == "reset" and state.get("status") in {"won", "lost"})
    )


def identity(session, room_id):
    return hashlib.sha256(f"demo-room:{room_id}:{session.key}".encode()).hexdigest()


def find_member(db, room, session):
    return db.scalar(select(GroupMember).where(
        GroupMember.group_id == room.id,
        GroupMember.user_id.is_(None),
        GroupMember.guest_token_hash == identity(session, room.id),
    ))


def require_player(request, db, room):
    user = groups.core().current_user(request, db)
    session = demo_mode.live_session(db, request)
    if not session or not user or not user.can("groups.join"):
        raise HTTPException(403, "Sign in as a demo player and open the room invite.")
    member = find_member(db, room, session)
    if not member:
        raise HTTPException(403, "Open the room invite to join this Group Solve.")
    return SimpleNamespace(id=-member.id, display_name=member.guest_name, is_admin=False, is_guest=True)


def admit(request, db, csrf):
    demo_mode.require_csrf(request, csrf)
    user = groups.core().current_user(request, db)
    if not user or not user.can("groups.join"):
        server_demo.sign_in(request, db, "player", csrf)
    session = demo_mode.live_session(db, request)
    if not session:
        raise HTTPException(403, "Your demo session expired. Please sign in again.")
    return session


def add_member(db, room, session):
    groups.writable(room)
    member = find_member(db, room, session)
    if member:
        return
    count = groups.active_role_count(db, room, "player")
    if count >= PLAYER_LIMIT:
        raise HTTPException(409, "This demo room is full. Ask your group to start another room.")
    db.add(GroupMember(
        group_id=room.id, guest_name=f"Player {count + 1}",
        guest_token_hash=identity(session, room.id), seen_at=groups.now(),
    ))


def open_room(request, db, csrf, puzzle_id):
    puzzles = server_demo.group_puzzles(db)
    default = next((puzzle for puzzle in puzzles if puzzle.puzzle_type == "sudoku" and puzzle.difficulty == "easy"), None)
    puzzle = next((item for item in puzzles if item.id == puzzle_id), None) if puzzle_id else default
    if puzzle is None:
        raise HTTPException(404, "This puzzle is unavailable for Group Solve on the demo.")
    session = admit(request, db, csrf)
    # Select the same board to resume it without replacing other active rooms.
    db.execute(select(AppSetting).where(AppSetting.key == demo_mode.SETTING).with_for_update()).scalar_one()
    code = identity(session, "creator" if puzzle is default else f"creator:{puzzle.id}")[:12].upper()
    room = db.scalar(select(GroupSolve).where(GroupSolve.code == code).with_for_update())
    if room and groups.utc(room.expires_at) <= groups.now():
        db.delete(room)
        db.flush()
        room = None
    if room is None:
        count = db.scalar(select(func.count()).select_from(GroupSolve).where(
            GroupSolve.id.like("demo-live-%"), GroupSolve.expires_at > groups.now(),
        ))
        if count >= ROOM_LIMIT:
            raise HTTPException(429, "All demo rooms are in use. Try again in a few minutes.")
        config = demo_mode.enabled_settings(db)
        host = db.scalar(select(User).where(User.display_name == "Demo Moderator"))
        state = groups.configure_collaboration(get_puzzle_type(puzzle.puzzle_type), {"answers": {}}, {}, puzzle.solution_payload)
        room = GroupSolve(
            id=f"demo-live-{secrets.token_hex(8)}", code=code, puzzle_id=puzzle.id,
            revision_number=puzzle.revision_number, host_id=host.id, state=state,
            participant_limit=PLAYER_LIMIT, allow_spectators=False,
            expires_at=groups.now() + timedelta(minutes=config.ttl_minutes),
        )
        db.add(room)
        db.flush()
    add_member(db, room, session)
    db.commit()
    return board_redirect(room)


def join_room(request, db, room_id, csrf):
    if not room_available(db.get(GroupSolve, room_id)):
        return RedirectResponse(f"/groups/{room_id}", status_code=303, headers=demo_mode.HEADERS)
    session = admit(request, db, csrf)
    room = groups.group_for(db, room_id, lock=True)
    add_member(db, room, session)
    db.commit()
    groups.publish_state_change(room.id)
    return board_redirect(room)


def board_redirect(room):
    return RedirectResponse(f"/puzzles/{room.puzzle_id}?group={room.id}", status_code=303, headers=demo_mode.HEADERS)


def room_available(room):
    return room is not None and not room.closed and groups.utc(room.expires_at) > groups.now()


def invite_page(request, db, room_id):
    room = db.get(GroupSolve, room_id)
    user = groups.core().current_user(request, db)
    session = demo_mode.live_session(db, request)
    available = room_available(room)
    if available and user and user.can("groups.join") and session and find_member(db, room, session):
        return board_redirect(room)
    return groups.core().templates.TemplateResponse(
        request, "server_demo_group_invite.html",
        {
            "current_user": user,
            "room": room if available else None,
            "puzzle_title": db.get(Puzzle, room.puzzle_id).title if available else None,
            "demo_group_puzzles": [] if available else server_demo.group_puzzles(db),
            "demo_csrf": demo_mode.csrf_token(request),
        },
        status_code=200 if available else 410,
        headers=demo_mode.HEADERS,
    )


def cleanup(db):
    expired = db.scalars(select(GroupSolve).where(
        GroupSolve.id.like("demo-live-%"), GroupSolve.expires_at <= groups.now(),
    ).with_for_update(skip_locked=True))
    for room in expired:
        db.delete(room)
