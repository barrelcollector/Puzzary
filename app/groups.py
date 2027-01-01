"""Persistent Group Solve sessions with opt-in, group-scoped guests."""
from datetime import datetime, timedelta, timezone
from typing import Literal
from copy import deepcopy
from collections import deque
import os
import secrets
import threading
import time
import uuid
import hashlib
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket
from pydantic import BaseModel, Field
from sqlalchemy import select, func, update
from sqlalchemy.orm import Session

from app import group_history, group_teams, server_demo
from app.database import get_db
from app.models import GroupSolve, GroupMember, GroupAction, Puzzle, User
from app.puzzles import get_puzzle_type, list_puzzle_types
from app.group_presence import publish_state_change
from app.permissions import puzzle_is_unlisted, puzzle_is_published
from app.puzzle_revisions import assert_group_version, ensure_head, locked_puzzle

router = APIRouter()
SERVER_LIMIT = 50
SPECTATOR_LIMIT = 50
HOST_RECONNECT_GRACE_SECONDS = max(1, min(300, int(os.getenv('GROUP_HOST_RECONNECT_GRACE_SECONDS', '30'))))
MEMBER_ONLINE_SECONDS = 20
PASSWORD_ATTEMPT_LIMIT = 5
PASSWORD_ATTEMPT_WINDOW_SECONDS = 60
password_attempts: dict[tuple[str, str], deque[float]] = {}
password_attempt_lock = threading.Lock()
LOBBY_RATE_LIMIT = 60
LOBBY_RATE_WINDOW_SECONDS = 60
lobby_requests: dict[str, deque[float]] = {}
lobby_request_lock = threading.Lock()


@router.websocket('/api/groups/{group_id}/presence/ws')
async def presence_socket(socket: WebSocket, group_id: str):
    from app.group_presence import stream_presence
    await stream_presence(socket, group_id)


def core():
    from app import main
    return main


def now():
    return datetime.now(timezone.utc)


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


class GroupOptions(BaseModel):
    participant_limit: int = Field(default=0, ge=0, le=SERVER_LIMIT)
    approval_required: bool = False
    allow_guests: bool = False
    password: str = Field(default='', max_length=128)
    remove_password: bool = False
    public_lobby: bool = False
    allow_spectators: bool | None = None
    join_locked: bool = False
    edits_paused: bool = False
    moderator_undo: bool | None = None
    puzzle_options: dict[str, str] = Field(default_factory=dict, max_length=20)


class Join(BaseModel):
    code: str = Field(min_length=1, max_length=26)
    spectator: bool | None = None


class GuestJoin(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    password: str = Field(default='', max_length=128)
    puzzle_password: str = Field(default='', max_length=128)
    spectator: bool = False


class MoveGroup(BaseModel):
    puzzle_id: str = Field(min_length=1, max_length=26)
    revision: int = Field(ge=0)


def participant_id(member):
    return member.user_id if member.user_id is not None else -member.id


def participant_color(index):
    """Stable, session-unique colors; text labels keep color from being the only cue."""
    hue = (index * 137.508 + 188) % 360
    return f'hsl({hue:.1f} 68% 34%)'


def guests_allowed(db, group):
    host = db.get(User, group.host_id)
    puzzle = db.get(Puzzle, group.puzzle_id)
    return bool(group.allow_guests and host and host.can('groups.guests') and puzzle and not puzzle_is_unlisted(puzzle))


def password_attempt_key(request, group):
    return group.id, request.client.host if request.client else 'unknown'


def require_group_password(request, group, password):
    if not group.password_hash:
        return
    key = password_attempt_key(request, group)
    timestamp = time.monotonic()
    with password_attempt_lock:
        attempts = password_attempts.setdefault(key, deque())
        while attempts and timestamp - attempts[0] >= PASSWORD_ATTEMPT_WINDOW_SECONDS:
            attempts.popleft()
        if len(attempts) >= PASSWORD_ATTEMPT_LIMIT:
            retry = max(1, int(PASSWORD_ATTEMPT_WINDOW_SECONDS - (timestamp - attempts[0])))
            raise HTTPException(429, 'Too many incorrect password attempts. Try again shortly.', headers={'Retry-After': str(retry)})
    if not core().verify_password(password, group.password_hash):
        with password_attempt_lock:
            password_attempts.setdefault(key, deque()).append(timestamp)
        raise HTTPException(401, 'The session password is incorrect.')
    with password_attempt_lock:
        password_attempts.pop(key, None)


def update_group_password(group, password, remove=False):
    if password and remove:
        raise HTTPException(422, 'Enter a new password or remove the existing password, not both')
    if password:
        error = core().password_error(password)
        if error:
            raise HTTPException(422, error)
        group.password_hash = core().hash_password(password)
    elif remove:
        group.password_hash = None
    if password or remove:
        with password_attempt_lock:
            for key in [key for key in password_attempts if key[0] == group.id]:
                password_attempts.pop(key, None)


def require_lobby_rate(request):
    key = request.client.host if request.client else 'unknown'
    timestamp = time.monotonic()
    with lobby_request_lock:
        requests = lobby_requests.setdefault(key, deque())
        while requests and timestamp - requests[0] >= LOBBY_RATE_WINDOW_SECONDS:
            requests.popleft()
        if len(requests) >= LOBBY_RATE_LIMIT:
            retry = max(1, int(LOBBY_RATE_WINDOW_SECONDS - (timestamp - requests[0])))
            raise HTTPException(429, 'Too many lobby refreshes. Try again shortly.', headers={'Retry-After': str(retry)})
        requests.append(timestamp)


def puzzle_is_public(puzzle):
    return (puzzle_is_published(puzzle) and not puzzle_is_unlisted(puzzle)
            and not (puzzle.auto_archive_at and utc(puzzle.auto_archive_at) <= now()))


def public_lobby_items(db, q='', puzzle_type='', available='any', password='any', sort='recent'):
    query = q.strip().casefold()[:160]
    valid_types = {item.slug for item in list_puzzle_types()}
    selected_type = puzzle_type if puzzle_type in valid_types else ''
    available = available if available in {'any', 'open', 'full', 'locked'} else 'any'
    password = password if password in {'any', 'required', 'not_required'} else 'any'
    sort = sort if sort in {'recent', 'newest', 'players'} else 'recent'
    active = (select(
        GroupMember.group_id,
        func.count().filter(GroupMember.role == 'player').label('players'),
        func.count().filter(GroupMember.role == 'spectator').label('spectators'),
    ).where(GroupMember.status == 'active').group_by(GroupMember.group_id).subquery())
    activity = (select(GroupAction.group_id, func.max(GroupAction.created_at).label('last_at'))
                .group_by(GroupAction.group_id).subquery())
    statement = (select(GroupSolve, Puzzle, User, func.coalesce(active.c.players, 0),
                        func.coalesce(active.c.spectators, 0), activity.c.last_at)
        .join(Puzzle, Puzzle.id == GroupSolve.puzzle_id)
        .join(User, User.id == GroupSolve.host_id)
        .outerjoin(active, active.c.group_id == GroupSolve.id)
        .outerjoin(activity, activity.c.group_id == GroupSolve.id)
        .where(GroupSolve.public_lobby == True, GroupSolve.closed == False,
               GroupSolve.expires_at > now(), User.is_active == True))
    if query:
        statement = statement.where(Puzzle.title.icontains(query, autoescape=True))
    if selected_type:
        statement = statement.where(Puzzle.puzzle_type == selected_type)
    if password == 'required':
        statement = statement.where(GroupSolve.password_hash.is_not(None))
    elif password == 'not_required':
        statement = statement.where(GroupSolve.password_hash.is_(None))
    if sort == 'players':
        statement = statement.order_by(func.coalesce(active.c.players, 0).desc(), GroupSolve.created_at.desc())
    elif sort == 'newest':
        statement = statement.order_by(GroupSolve.created_at.desc())
    else:
        statement = statement.order_by(func.coalesce(activity.c.last_at, GroupSolve.created_at).desc())
    rows = db.execute(statement.limit(250)).all()
    items = []
    for group, puzzle, host, player_count, spectator_count, last_at in rows:
        if not puzzle_is_public(puzzle):
            continue
        limit = group.participant_limit or SERVER_LIMIT
        full = player_count >= limit
        locked = bool(group.join_locked)
        unavailable = full or locked
        if ((available == 'open' and unavailable)
                or (available == 'full' and not full)
                or (available == 'locked' and not locked)):
            continue
        protected = bool(group.password_hash)
        if (password == 'required' and not protected) or (password == 'not_required' and protected):
            continue
        in_progress = group.revision > group.puzzle_started_revision
        plugin = get_puzzle_type(puzzle.puzzle_type)
        activity_at = utc(last_at or group.created_at)
        items.append({
            'id': group.id,
            'url': f'/groups/{group.id}',
            'puzzle_title': puzzle.title,
            'puzzle_type': puzzle.puzzle_type,
            'puzzle_type_label': plugin.label if plugin else puzzle.puzzle_type.replace('_', ' ').title(),
            'host_name': host.display_name,
            'players': player_count,
            'spectators': spectator_count,
            'team_count': len(group.teams),
            'spectator_capacity': SPECTATOR_LIMIT,
            'spectator_joinable': group.allow_spectators and not locked and spectator_count < SPECTATOR_LIMIT,
            'capacity': limit,
            'password_protected': protected,
            'puzzle_password_protected': bool(puzzle.access_password_hash),
            'guest_allowed': bool(group.allow_guests and host.can('groups.guests')),
            'joinable': not unavailable,
            'status': 'locked' if locked else 'full' if full else 'in_progress' if in_progress else 'open',
            'status_label': 'Joining locked by host' if locked else 'Player slots full' if full else 'In progress - late joining allowed' if in_progress else 'Open for joining',
            'created_at': utc(group.created_at).isoformat(),
            'activity_at': activity_at.isoformat(),
        })
    return {'groups': items[:100], 'filters': {'q': q.strip()[:160], 'puzzle_type': selected_type,
                                                'available': available, 'password': password, 'sort': sort}}


def can_manage_group(user, group):
    return not getattr(user, 'is_guest', False) and (user.can('groups.manage_any') or (user.id == group.host_id and user.can('groups.moderate')))


def can_moderate_session(db, group, user):
    if not can_manage_group(user, group):
        return False
    if user.id == group.host_id:
        return True
    return db.scalar(select(GroupMember.id).where(
        GroupMember.group_id == group.id, GroupMember.user_id == user.id,
        GroupMember.status == 'active', GroupMember.role == 'spectator',
    )) is None


def settings_result(db, group, user):
    """Return full state to participants and a non-sensitive receipt to global moderators."""
    member = db.scalar(select(GroupMember).where(
        GroupMember.group_id == group.id, GroupMember.user_id == user.id,
    ))
    if member and member.status == 'active':
        return snapshot(db, group, user)
    return {
        'id': group.id, 'revision': group.revision,
        'participant_limit': group.participant_limit,
        'approval_required': group.approval_required,
        'allow_guests': guests_allowed(db, group),
        'password_protected': bool(group.password_hash),
        'public_lobby': bool(group.public_lobby),
        'allow_spectators': bool(group.allow_spectators),
        'join_locked': bool(group.join_locked),
        'edits_paused': bool(group.edits_paused),
        'moderator_undo': group.moderator_undo,
    }


def require_group_user(request, db, group, *, spectator=False):
    if server_demo.is_live_room(group.id):
        from app.server_demo_groups import require_player

        return require_player(request, db, group)
    try:
        user = core().require_api_user(request, db)
        from app.permissions import can_view, require
        require(user, 'groups.join')
        if not can_view(user, db.get(Puzzle, group.puzzle_id), play=True):
            raise HTTPException(403, 'Puzzle access denied')
        if not getattr(user, 'is_guest_link', False):
            return user
    except HTTPException as error:
        if error.status_code != 401 or request.headers.get('authorization'):
            raise
    token = request.session.get('group_guests', {}).get(group.id, '')
    guest_access_allowed = guests_allowed(db, group)
    share_user = core().guest_link_user_for_puzzle(request, db, group.puzzle_id, require_group_solve=True)
    if share_user is not None and group.allow_guests:
        host = db.get(User, group.host_id)
        guest_access_allowed = bool(host and host.can('groups.guests'))
    if not token and guest_access_allowed and not group.password_hash:
        if share_user is not None:
            group = group_for(db, group.id, True)
            writable(group)
            host = db.get(User, group.host_id)
            if (not group.allow_guests or not host or not host.can('groups.guests')
                    or group.password_hash or group.puzzle_id != share_user.guest_link.puzzle_id):
                raise HTTPException(401, 'Sign in or join this group as a guest')
            core().require_puzzle_access(request, db.get(Puzzle, group.puzzle_id))
            if group.join_locked:
                raise HTTPException(409, 'This Group Solve is not accepting new participants')
            existing = db.execute(select(GroupMember, User).outerjoin(User, GroupMember.user_id == User.id)
                                  .where(GroupMember.group_id == group.id)).all()
            if len(existing) >= 200:
                raise HTTPException(429, 'Guest join limit reached')
            role = 'spectator' if spectator else 'player'
            require_role_slot(db, group, role)
            name = share_user.display_name
            if any(name.casefold() == (user.display_name if user else member.guest_name or '').casefold()
                   for member, user in existing):
                raise HTTPException(409, 'That name is already used in this group')
            token = secrets.token_urlsafe(32)
            member = GroupMember(
                group_id=group.id,
                guest_name=name,
                guest_token_hash=hashlib.sha256(token.encode()).hexdigest(),
                role=role,
                status='pending' if group.approval_required else 'active',
                seen_at=now(),
            )
            db.add(member)
            db.commit()
            sessions = dict(request.session.get('group_guests', {}))
            if len(sessions) >= 20:
                sessions.pop(next(iter(sessions)))
            sessions[group.id] = token
            request.session['group_guests'] = sessions
            publish_state_change(group.id)
    if not token or not guest_access_allowed:
        raise HTTPException(401, 'Sign in or join this group as a guest')
    member = db.scalar(select(GroupMember).where(
        GroupMember.group_id == group.id, GroupMember.user_id.is_(None),
        GroupMember.guest_token_hash == hashlib.sha256(token.encode()).hexdigest()))
    if not member:
        raise HTTPException(401, 'Guest session not found')
    core().require_puzzle_access(request, db.get(Puzzle, group.puzzle_id))
    return SimpleNamespace(id=-member.id, display_name=member.guest_name, is_admin=False, is_guest=True)


def member_identity(user):
    return GroupMember.id == -user.id if getattr(user, 'is_guest', False) else GroupMember.user_id == user.id


class Action(BaseModel):
    action_id: uuid.UUID
    revision: int = Field(ge=0)
    puzzle_id: str | None = Field(default=None, max_length=26)
    kind: Literal['patch', 'check', 'hint', 'reveal', 'clue', 'reveal_entry', 'check_entry',
                  'reveal_cell', 'flag', 'reset', 'undo', 'redo'] = 'patch'
    target: str = Field(default='', max_length=80)
    target_revision: int | None = Field(default=None, gt=0)
    changes: dict[str, str] = Field(default_factory=dict, max_length=4096)


class MemberControl(BaseModel):
    user_id: int
    action: Literal['approve', 'kick', 'remove', 'player', 'spectator']


class HostTransfer(BaseModel):
    user_id: int = Field(gt=0)


class Pointer(BaseModel):
    key: str = Field(default='', max_length=80)
    x: float = Field(ge=0, le=1, allow_inf_nan=False)
    y: float = Field(ge=0, le=1, allow_inf_nan=False)


class Presence(BaseModel):
    pointer: Pointer | None = None
    focus: str = Field(default='', max_length=80)
    caret: int | None = Field(default=None, ge=0, le=16)
    selection_end: int | None = Field(default=None, ge=0, le=16)
    entry: list[str] = Field(default_factory=list, max_length=100)


def presence_members(db, group, user):
    rows = db.execute(select(GroupMember, User).outerjoin(User, GroupMember.user_id == User.id)
                      .where(GroupMember.group_id == group.id).order_by(GroupMember.id)).all()
    result = []
    moderator = can_manage_group(user, group) and not any(
        participant_id(member) == user.id and member.status == 'active' and member.role == 'spectator'
        for member, _ in rows
    )
    assignments = group_teams.membership(group.teams)
    for color_index, (member, account) in enumerate(rows):
        if member.status != 'active' and not moderator:
            continue
        online = bool(member.seen_at and (now()-utc(member.seen_at)).total_seconds() < MEMBER_ONLINE_SECONDS)
        value = member.presence or {}
        fresh = online and now().timestamp() - value.get('updated_at', 0) < 4
        result.append({'user_id': participant_id(member), 'name': account.display_name if account else member.guest_name,
                       'guest': account is None, 'status': member.status,
                       'role': member.role or 'player',
                       'team_id': assignments.get(participant_id(member)) if member.status == 'active' and member.role == 'player' else None,
                       'color': participant_color(color_index), 'marker': color_index + 1,
                       'online': online, 'focus': member.focus if online and member.role == 'player' else '',
                       'presence': value if fresh and member.status == 'active' and member.role == 'player' else {}})
    return result


def group_for(db, group_id, lock=False):
    query = select(GroupSolve).where(GroupSolve.id == group_id)
    if lock:
        if db.get_bind().dialect.name == 'sqlite':
            # SQLite serializes writers, but SELECT FOR UPDATE is ignored.
            table = GroupSolve.__table__
            db.execute(update(table).where(table.c.id == group_id).values(revision=table.c.revision))
        query = query.with_for_update().execution_options(populate_existing=True)
    group = db.scalar(query)
    if not group: raise HTTPException(404, 'Group Solve not found')
    return group


def authorized_group(request, db, group_id, *, lock=False):
    group = group_for(db, group_id)
    puzzle_id = group.puzzle_id
    user = require_group_user(request, db, group)
    # Authentication can commit token or guest activity, releasing any prior lock.
    if lock:
        group = group_for(db, group_id, True)
    if group.puzzle_id != puzzle_id:
        raise HTTPException(409, 'The group moved; synchronize before continuing')
    return group, user


def member_for(db, group, user, active=True):
    member = db.scalar(select(GroupMember).where(GroupMember.group_id == group.id, member_identity(user)))
    if not member or (active and member.status != 'active'):
        raise HTTPException(403, 'Join this Group Solve first; approval may be required')
    return member


def host_capable(user):
    return bool(user and user.is_active and user.can('groups.host') and user.can('groups.moderate'))


def host_candidates(db, group, *, connected_only=True, exclude_user_ids=()):
    cutoff = now() - timedelta(seconds=MEMBER_ONLINE_SECONDS)
    rows = db.execute(
        select(GroupMember, User).join(User, GroupMember.user_id == User.id)
        .where(GroupMember.group_id == group.id, GroupMember.status == 'active',
               GroupMember.role == 'player')
        .order_by(GroupMember.id)
    ).all()
    excluded = set(exclude_user_ids)
    return [
        (member, account) for member, account in rows
        if account.id not in excluded and host_capable(account)
        and (not connected_only or (member.seen_at is not None and utc(member.seen_at) >= cutoff))
    ]


def change_host(group, target, *, reason):
    previous = group.host_id
    group.public_lobby = False
    if target is None:
        group.closed = True
        group.revision += 1
        return {'previous_host_id': previous, 'host_id': None, 'reason': reason, 'closed': True}
    group.host_id = target.user_id
    group.revision += 1
    return {'previous_host_id': previous, 'host_id': target.user_id, 'reason': reason, 'closed': False}


def transfer_after_departure(db, group, departing_user_id, *, reason, connected_only=True):
    candidates = host_candidates(db, group, connected_only=connected_only, exclude_user_ids={departing_user_id})
    return change_host(group, candidates[0][0] if candidates else None, reason=reason)


def maybe_transfer_disconnected_host(db, group):
    if group.closed or server_demo.is_live_room(group.id):
        return None
    host_member = db.scalar(select(GroupMember).where(
        GroupMember.group_id == group.id, GroupMember.user_id == group.host_id
    ))
    cutoff = now() - timedelta(seconds=HOST_RECONNECT_GRACE_SECONDS)
    if host_member and host_member.status == 'active' and host_member.seen_at is not None and utc(host_member.seen_at) >= cutoff:
        return None
    departing_user_id = group.host_id
    if host_member and host_member.status == 'active':
        host_member.status = 'left'
        remove_team_assignment(group, host_member)
        host_member.focus = ''
        host_member.presence = None
    return transfer_after_departure(db, group, departing_user_id, reason='disconnected')


def writable(group):
    if group.closed or utc(group.expires_at) <= now():
        raise HTTPException(409, 'This Group Solve is closed or expired')


def active_role_count(db, group, role):
    return db.scalar(select(func.count()).select_from(GroupMember).where(
        GroupMember.group_id == group.id, GroupMember.status == 'active', GroupMember.role == role,
    ))


def require_role_slot(db, group, role):
    if role == 'spectator' and not group.allow_spectators:
        raise HTTPException(409, 'The host has disabled spectators')
    limit = SPECTATOR_LIMIT if role == 'spectator' else (group.participant_limit or SERVER_LIMIT)
    if active_role_count(db, group, role) >= limit:
        raise HTTPException(409, 'Spectator limit reached' if role == 'spectator' else 'Player limit reached')


def clear_member_presence(member):
    member.focus = ''
    member.presence = None


def collaboration_context(db, group):
    participants = list(map(participant_id, db.scalars(
        select(GroupMember).where(GroupMember.group_id == group.id, GroupMember.status == 'active',
                                  GroupMember.role == 'player').order_by(GroupMember.id)
    )))
    return group_teams.context(group.teams, participants)


def remove_team_assignment(group, member):
    if group.teams:
        group.teams = group_teams.remove_participant(group.teams, participant_id(member))


def record_moderation_event(db, group, user, target: str, changes: dict[str, str]) -> None:
    """Persist a public, solution-free audit event for a host moderation action."""
    group.revision += 1
    db.add(GroupAction(
        group_id=group.id,
        action_id=str(uuid.uuid4()),
        user_id=None if getattr(user, 'is_guest', False) else user.id,
        guest_member_id=-user.id if getattr(user, 'is_guest', False) else None,
        revision=group.revision,
        kind='moderation',
        target=target[:80],
        changes={str(key)[:80]: str(value)[:80] for key, value in changes.items()},
        contributions=[],
        created_at=now(),
    ))
    group_history.trim_history(db, group.id)


def configure_collaboration(plugin, state, options, solution):
    if any(len(k) > 80 or len(v) > 80 for k, v in options.items()):
        raise HTTPException(422, 'Group option too long')
    if options and not plugin.collaboration_setup:
        raise HTTPException(422, 'This puzzle has no group options')
    try:
        return plugin.collaboration_setup(state, options, solution) if plugin.collaboration_setup else state
    except ValueError as error:
        raise HTTPException(422, str(error))


def attribution_events(plugin, before, after, action, changed):
    """Return public contribution facts without copying answer values or solution data."""
    events = [{'key': key, 'type': 'answer', 'label': '', 'current': bool(value)}
              for key, value in changed.items()]
    before_words = {str(value) for value in before.get('found_words', [])}
    for word in sorted({str(value) for value in after.get('found_words', [])} - before_words):
        events.append({'key': f'word:{word}', 'type': 'found_word', 'label': word, 'current': True})
    before_units = {str(value) for value in before.get('progressive_completed', [])}
    for unit in sorted({str(value) for value in after.get('progressive_completed', [])} - before_units):
        events.append({'key': f'unit:{unit}', 'type': 'completed_unit', 'label': unit.replace(':', ' '), 'current': True})
    before_states = before.get('states', [])
    for index, value in enumerate(after.get('states', [])):
        if value == 'correct' and (index >= len(before_states) or before_states[index] != 'correct'):
            events.append({'key': f'entry:{index}', 'type': 'completed_entry', 'label': f'Entry {index + 1}', 'current': True})
    if plugin.collaboration_attribution:
        events.extend(plugin.collaboration_attribution(before, after, action))
    clean = []
    seen = set()
    for event in events:
        key = str(event.get('key', ''))[:80]
        event_type = str(event.get('type', 'action'))[:32]
        if not key or (key, event_type) in seen:
            continue
        seen.add((key, event_type))
        clean.append({'key': key, 'type': event_type, 'label': str(event.get('label', ''))[:80],
                      'current': bool(event.get('current', True))})
    return clean


def apply_attribution(state, events, actor, kind, revision, created_at):
    attribution = deepcopy(state.get('_attribution', {}))
    owners = dict(attribution.get('owners', {}))
    for event in events:
        if event['current']:
            owners[event['key']] = {'user_id': actor, 'kind': kind, 'revision': revision,
                                    'at': created_at.isoformat(), 'type': event['type'], 'label': event['label']}
        else:
            owners.pop(event['key'], None)
    attribution['owners'] = owners
    contributors = dict(attribution.get('contributors', {}))
    item = dict(contributors.get(str(actor), {'user_id': actor, 'actions': 0, 'edits': 0,
        'found_words': 0, 'completed_entries': 0, 'hints': 0, 'reveals': 0, 'checks': 0, 'clues': 0}))
    item['actions'] += 1
    item['edits'] += len(events)
    item['found_words'] += sum(event['type'] == 'found_word' for event in events)
    item['completed_entries'] += sum(event['type'] in ('completed_entry', 'completed_unit') for event in events)
    category = ('reveals' if kind in ('reveal', 'reveal_entry') else
                'checks' if kind in ('check', 'check_entry') else f'{kind}s')
    if category in item:
        item[category] += 1
    item['last_at'] = created_at.isoformat()
    contributors[str(actor)] = item
    attribution['contributors'] = contributors
    state['_attribution'] = attribution
    return state


def snapshot(db, group, user):
    puzzle = db.get(Puzzle, group.puzzle_id)
    assert_group_version(db, group, puzzle)
    plugin = get_puzzle_type(puzzle.puzzle_type)
    if not plugin or not plugin.collaboration: raise HTTPException(410, 'Collaboration plugin is unavailable')
    context = collaboration_context(db, group)
    found, total = plugin.progress_counter(group_teams.progress_state(group.state, context), puzzle.solution_payload)
    members = db.execute(select(GroupMember, User).outerjoin(User, GroupMember.user_id == User.id)
                         .where(GroupMember.group_id == group.id).order_by(GroupMember.id)).all()
    actions = group_history.actions_for_visit(db, group)
    recent = actions[:20]
    names = {participant_id(m): u.display_name if u else m.guest_name for m, u in members}
    styles = {participant_id(m): {'color': participant_color(index), 'marker': index + 1}
              for index, (m, _u) in enumerate(members)}
    contributor_data = {}
    for raw in group.state.get('_attribution', {}).get('contributors', {}).values():
        actor = raw.get('user_id')
        contributor_data[actor] = {**raw, 'name': names.get(actor, 'Player'),
            **styles.get(actor, {'color': participant_color(len(styles)), 'marker': len(styles) + 1}), 'current': 0}
    for owner in group.state.get('_attribution', {}).get('owners', {}).values():
        actor = owner.get('user_id')
        if actor not in contributor_data:
            contributor_data[actor] = {'user_id': actor, 'name': names.get(actor, 'Player'),
                **styles.get(actor, {'color': participant_color(len(styles)), 'marker': len(styles) + 1}),
                'actions': 0, 'edits': 0, 'found_words': 0, 'completed_entries': 0,
                'hints': 0, 'reveals': 0, 'checks': 0, 'clues': 0, 'current': 0, 'last_at': owner.get('at')}
        contributor_data[actor]['current'] += 1
    current_member = member_for(db, group, user, active=False)
    moderator = current_member.role != 'spectator' and can_manage_group(user, group)
    transfer_candidates = [member.user_id for member, _account in host_candidates(db, group)] if moderator else []
    public_state = deepcopy(group.state)
    has_player_penalties = 'player_penalties' in public_state
    player_penalties = public_state.pop('player_penalties', {})
    if has_player_penalties and isinstance(player_penalties, dict):
        public_state['current_penalty'] = player_penalties.get(str(user.id), {})
    is_closed = group.closed or utc(group.expires_at) <= now()
    can_override = group.moderator_undo and moderator
    history = group_history.activity_feed(
        group, plugin, actions, user, names, styles, can_override=can_override,
        read_only=is_closed or group.edits_paused or current_member.role == 'spectator'
        or current_member.status != 'active', format_time=utc,
    )
    return {'id': group.id, 'code': group.code, 'puzzle_id': group.puzzle_id,
            'host_id': group.host_id, 'user_id': user.id, 'revision': group.revision,
            'puzzle_epoch': group.puzzle_started_revision,
            'state': public_state, 'found_count': found, 'expected_count': total,
            'context': context,
            'teams': context['teams'],
            'completion_message': puzzle.completion_message or '',
            'completed': total > 0 and found == total,
            'puzzle_revision': group.revision_number,
            'closed': is_closed,
            'expires_at': group.expires_at.isoformat(),
            'participant_limit': group.participant_limit, 'server_limit': SERVER_LIMIT,
            'allow_spectators': bool(group.allow_spectators), 'spectator_capacity': SPECTATOR_LIMIT,
            'player_count': len(context['participants']),
            'spectator_count': sum(member.status == 'active' and member.role == 'spectator' for member, _ in members),
            'approval_required': group.approval_required,
            'allow_guests': guests_allowed(db, group),
            'password_protected': bool(group.password_hash),
            'public_lobby': bool(group.public_lobby),
            'join_locked': bool(group.join_locked),
            'edits_paused': bool(group.edits_paused),
            'moderator_undo': group.moderator_undo,
            'role': current_member.role or 'player',
            'can_allow_guests': moderator and user.can('groups.guests'),
            'can_moderate': moderator,
            'can_transfer_host': moderator,
            'host_transfer_candidates': transfer_candidates,
            'host_reconnect_grace_seconds': HOST_RECONNECT_GRACE_SECONDS,
            'is_guest': getattr(user, 'is_guest', False),
            'url': f'/puzzles/{group.puzzle_id}?group={group.id}',
            'invite_url': f'/groups/{group.id}',
            'members': presence_members(db, group, user),
            'contributors': sorted(contributor_data.values(), key=lambda item: (-item['current'], -item['actions'], item['name'].casefold())),
            'history': history,
            'recent': [{'revision': a.revision, 'user_id': group_history.action_actor(a),
                        'name': names.get(group_history.action_actor(a), 'Player'),
                        'kind': a.kind, 'target': group_history.public_target(a), 'at': utc(a.created_at).isoformat(),
                        'keys': ([event.get('key') for event in (a.contributions or []) if event.get('key')]
                                 or list(a.changes or {}))}
                       for a in recent]}


@router.post('/api/puzzles/{puzzle_id}/groups')
def create_group(puzzle_id: str, payload: GroupOptions, request: Request, db: Session = Depends(get_db)):
    user = core().require_api_user(request, db)
    if payload.allow_guests and not user.can('groups.guests'):
        raise HTTPException(403, 'Only an admin host can allow guests')
    puzzle = locked_puzzle(db, puzzle_id)
    if not puzzle_is_published(puzzle): raise HTTPException(409, 'Publish this puzzle before starting Group Solve')
    plugin = get_puzzle_type(puzzle.puzzle_type)
    if not plugin or not plugin.collaboration: raise HTTPException(400, 'This plugin does not support Group Solve')
    count = db.scalar(select(func.count()).select_from(GroupSolve).where(
        GroupSolve.host_id == user.id, GroupSolve.closed == False, GroupSolve.expires_at > now()))
    if count >= 20: raise HTTPException(429, 'Close an existing Group Solve before creating another')
    group = GroupSolve(id=uuid.uuid4().hex[:24], code=secrets.token_hex(5).upper(),
                       puzzle_id=puzzle.id, host_id=user.id, revision_number=ensure_head(db, puzzle), state={'answers': {}}, cell_versions={},
                       expires_at=now()+timedelta(days=7), moderator_undo=bool(payload.moderator_undo),
                       **payload.model_dump(exclude={'moderator_undo', 'puzzle_options', 'password', 'remove_password'}, exclude_none=True))
    if payload.remove_password:
        raise HTTPException(422, 'A new session cannot remove a password')
    update_group_password(group, payload.password)
    group.state = configure_collaboration(plugin, group.state, payload.puzzle_options, puzzle.solution_payload)
    db.add(group); db.flush()
    db.add(GroupMember(group_id=group.id, user_id=user.id, status='active', seen_at=now()))
    db.commit()
    return snapshot(db, group, user)


@router.post('/api/groups/join')
def join_group(payload: Join, request: Request, db: Session = Depends(get_db)):
    code = payload.code.strip()
    group = db.scalar(select(GroupSolve).where((GroupSolve.code == code.upper()) | (GroupSolve.id == code)))
    if not group: raise HTTPException(404, 'Group Solve not found')
    original_puzzle_id = group.puzzle_id
    user = require_group_user(request, db, group, spectator=bool(payload.spectator))
    # Authentication may commit a token's usage timestamp before admission.
    group = group_for(db, group.id, True)
    puzzle = db.get(Puzzle, group.puzzle_id)
    if getattr(user, 'is_guest', False):
        if group.puzzle_id != original_puzzle_id:
            raise HTTPException(409, 'The group moved to another puzzle. Open the invite link again.')
        host = db.get(User, group.host_id)
        if not group.allow_guests or not host or not host.can('groups.guests'):
            raise HTTPException(403, 'Guest access is disabled for this group')
    else:
        from app.permissions import can_view
        if not can_view(user, puzzle, play=True):
            raise HTTPException(403, 'Puzzle access denied')
    core().require_puzzle_access(request, puzzle)
    member = db.scalar(select(GroupMember).where(GroupMember.group_id == group.id, member_identity(user)))
    if member and member.status == 'removed': raise HTTPException(403, 'You were removed from this session')
    if member and member.status == 'active': return snapshot(db, group, user)
    if member and member.status == 'pending':
        writable(group)
        return {'pending': True, 'url': f'/puzzles/{group.puzzle_id}?group={group.id}', 'id': group.id}
    if group.join_locked and user.id != group.host_id and not can_manage_group(user, group):
        raise HTTPException(409, 'This Group Solve is not accepting new participants')
    writable(group)
    role = (member.role if member else 'player') if payload.spectator is None else ('spectator' if payload.spectator else 'player')
    require_role_slot(db, group, role)
    if not member:
        member = GroupMember(group_id=group.id, user_id=user.id)
        db.add(member)
    member.role = role
    if role == 'spectator':
        remove_team_assignment(group, member)
    member.status = 'pending' if group.approval_required and user.id != group.host_id else 'active'
    member.seen_at = now()
    maybe_transfer_disconnected_host(db, group)
    db.commit()
    publish_state_change(group.id)
    return {'pending': True, 'url': f'/puzzles/{group.puzzle_id}?group={group.id}', 'id': group.id} if member.status == 'pending' else snapshot(db, group, user)


@router.post('/api/groups/{group_id}/guests')
def join_guest(group_id: str, payload: GuestJoin, request: Request, db: Session = Depends(get_db)):
    group = group_for(db, group_id, True)
    writable(group)
    if not guests_allowed(db, group):
        raise HTTPException(403, 'Guest access is disabled for this group')
    if group.join_locked:
        raise HTTPException(409, 'This Group Solve is not accepting new participants')
    if core().current_user(request, db):
        raise HTTPException(400, 'Signed-in players should join with their account')
    core().require_puzzle_access(request, db.get(Puzzle, group.puzzle_id), payload.puzzle_password)
    try:
        user = require_group_user(request, db, group)
    except HTTPException as error:
        if error.status_code != 401:
            raise
    else:
        member_for(db, group, user, active=False)
        return join_group(Join(code=group.id, spectator=payload.spectator), request, db)
    require_group_password(request, group, payload.password)
    name = payload.name.strip()
    if not name or any(ord(c) < 32 for c in name):
        raise HTTPException(422, 'Enter a display name')
    existing = db.execute(select(GroupMember, User).outerjoin(User, GroupMember.user_id == User.id)
                          .where(GroupMember.group_id == group.id)).all()
    if any(name.casefold() == (u.display_name if u else m.guest_name or '').casefold() for m, u in existing):
        raise HTTPException(409, 'That name is already used in this group')
    if len(existing) >= 200:
        raise HTTPException(429, 'Guest join limit reached')
    role = 'spectator' if payload.spectator else 'player'
    require_role_slot(db, group, role)
    token = secrets.token_urlsafe(32)
    member = GroupMember(group_id=group.id, guest_name=name,
                         guest_token_hash=hashlib.sha256(token.encode()).hexdigest(),
                         role=role,
                         status='pending' if group.approval_required else 'active', seen_at=now())
    db.add(member)
    db.commit()
    sessions = dict(request.session.get('group_guests', {}))
    if len(sessions) >= 20:
        sessions.pop(next(iter(sessions)))
    sessions[group.id] = token
    request.session['group_guests'] = sessions
    publish_state_change(group.id)
    return {'url': f'/puzzles/{group.puzzle_id}?group={group.id}', 'pending': member.status == 'pending'}


@router.get('/api/groups/lobby')
def public_group_lobby(request: Request, response: Response, q: str = '', puzzle_type: str = '', available: str = 'any',
                       password: str = 'any', sort: str = 'recent', db: Session = Depends(get_db)):
    require_lobby_rate(request)
    response.headers['Cache-Control'] = 'no-store'
    return public_lobby_items(db, q, puzzle_type, available, password, sort)


@router.get('/api/groups/{group_id}')
def read_group(group_id: str, request: Request, response: Response, focus: str = '', db: Session = Depends(get_db)):
    read_only_demo = server_demo.ENABLED and group_id == server_demo.ROOM_ID
    if read_only_demo or server_demo.is_live_room(group_id):
        response.headers['Cache-Control'] = 'private, no-store'
    group, user = authorized_group(request, db, group_id, lock=not read_only_demo)
    member = member_for(db, group, user)
    if read_only_demo:
        return snapshot(db, group, user)
    member.seen_at = now(); member.focus = '' if member.role == 'spectator' else focus[:80]
    host_change = maybe_transfer_disconnected_host(db, group)
    db.commit()
    if host_change: publish_state_change(group.id)
    return snapshot(db, group, user)


@router.get('/api/groups/{group_id}/invite')
def group_invitation(group_id: str, request: Request, db: Session = Depends(get_db)):
    user = core().require_api_user(request, db)
    group = group_for(db,group_id)
    member_for(db,group,user)
    return {'url':f'/groups/{group.id}'}


@router.post('/api/groups/{group_id}/actions')
def group_action(group_id: str, payload: Action, request: Request, db: Session = Depends(get_db)):
    group, user = authorized_group(request, db, group_id, lock=True)
    member = member_for(db, group, user); writable(group)
    if member.role == 'spectator':
        raise HTTPException(403, 'Spectators cannot change shared puzzle progress')
    if group.edits_paused:
        raise HTTPException(409, 'Shared puzzle edits are paused by the host')
    member.seen_at = now()
    host_change = maybe_transfer_disconnected_host(db, group)
    if host_change and group.closed:
        db.commit()
        publish_state_change(group.id)
        raise HTTPException(409, 'This Group Solve closed because no eligible host remained')
    writable(group)
    if ((payload.puzzle_id is not None and payload.puzzle_id != group.puzzle_id)
            or (group.puzzle_started_revision > 0 and payload.puzzle_id is None)):
        raise HTTPException(409, 'The group moved; reload the current puzzle before editing')
    if payload.revision < group.puzzle_started_revision:
        raise HTTPException(409, 'The group moved to another puzzle; open the current puzzle')
    duplicate = db.scalar(select(GroupAction).where(GroupAction.group_id == group.id, GroupAction.action_id == str(payload.action_id)))
    if duplicate:
        owner = group_history.action_actor(duplicate)
        if owner != user.id: raise HTTPException(409, 'Action ID already used')
        return snapshot(db, group, user)
    puzzle = db.get(Puzzle, group.puzzle_id)
    if server_demo.is_live_room(group_id):
        from app import demo_mode
        from app.server_demo_groups import allows_action

        if not allows_action(puzzle.puzzle_type, group.state, payload.kind) or request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "This action is unavailable in the demo room.")
        session = demo_mode.live_session(db, request)
        if not session:
            raise HTTPException(403, "Your demo session expired.")
        demo_mode.reserve_move(request, db, demo_mode.enabled_settings(db), session, session.run)
    if payload.revision > group.revision: raise HTTPException(409, 'Invalid future revision')
    if payload.revision < group.revision - group_history.HISTORY_LIMIT:
        raise HTTPException(409, 'Your session is behind the retained history; synchronize before editing')
    if payload.kind != 'patch' and payload.revision != group.revision:
        raise HTTPException(409, 'Group changed; retry after synchronizing')
    conflicts = [k for k in payload.changes if group.cell_versions.get(k, 0) > payload.revision]
    if conflicts: raise HTTPException(409, {'message': 'Another player changed these cells; your edit was not applied', 'keys': conflicts})
    plugin = get_puzzle_type(puzzle.puzzle_type)
    if not plugin or not plugin.collaboration: raise HTTPException(400, 'Plugin no longer supports Group Solve')
    if sum(len(k) + len(v) for k, v in payload.changes.items()) > 65536:
        raise HTTPException(413, 'Group patch is too large')
    if any(len(k) > 80 or len(v) > plugin.collaboration_value_limit for k, v in payload.changes.items()):
        raise HTTPException(422, 'Cell value too long')
    context = collaboration_context(db, group)
    action = {
        **payload.model_dump(mode='json'),
        '_actor': user.id,
        '_can_moderate': can_manage_group(user, group),
        **context,
    }
    before_state = deepcopy(group.state)
    reversed_action = None
    if payload.kind in group_history.CORRECTIONS:
        if payload.changes or payload.target or payload.target_revision is None:
            raise HTTPException(422, 'Choose an action from session history to reverse')
        actions = group_history.actions_for_visit(db, group)
        reversed_action = next((row for row in actions if row.revision == payload.target_revision), None)
        if reversed_action is None:
            raise HTTPException(409, 'That action is outside the retained history for this puzzle')
        if (payload.kind == 'redo') != (reversed_action.kind == 'undo'):
            raise HTTPException(422, 'Choose the matching Undo or Redo action')
        can_override = group.moderator_undo and can_manage_group(user, group)
        if group_history.action_actor(reversed_action) != user.id and not can_override:
            raise HTTPException(403, 'Only the player who made this move can change it')
        reason = group_history.correction_reason(
            group, plugin, reversed_action, actions, user.id, can_override=can_override, read_only=False,
        )
        if reason:
            raise HTTPException(409, reason)
        state = group_history.apply_inverse(plugin, before_state, reversed_action, action, puzzle.solution_payload)
        state['_attribution'] = deepcopy(before_state.get('_attribution', {}))
    else:
        if payload.target_revision is not None:
            raise HTTPException(422, 'A target revision is only valid for Undo or Redo')
        try:
            state = plugin.collaboration(group.state, action, puzzle.solution_payload)
        except ValueError as error:
            raise HTTPException(422, str(error))
    before = before_state.get('answers', {})
    after = state.get('answers', {})
    changed = {k: after.get(k, '') for k in set(before) | set(after) if before.get(k, '') != after.get(k, '')}
    if payload.kind == 'patch' and state == before_state:
        db.commit()
        if host_change:
            publish_state_change(group.id)
        return snapshot(db, group, user)
    group.revision += 1
    actor = participant_id(member)
    created_at = now()
    contributions = [] if reversed_action else attribution_events(plugin, before_state, state, action, changed)
    state = apply_attribution(state, contributions, actor, payload.kind, group.revision, created_at)
    undo_data = None
    if reversed_action:
        group_history.restore_owners(state, reversed_action)
        undo_data = group_history.inverse_patch(before_state, changed)
    elif payload.kind == 'patch' and group_history.reversible_patch(
        plugin, before_state, state, changed, payload.changes, contributions,
    ):
        undo_data = group_history.inverse_patch(before_state, changed)
    group.state = state
    group.cell_versions = {**group.cell_versions, **{k: group.revision for k in changed}}
    db.add(GroupAction(group_id=group.id, action_id=str(payload.action_id), user_id=member.user_id,
                       guest_member_id=member.id if member.user_id is None else None,
                       revision=group.revision, kind=payload.kind, target=payload.target,
                       changes=changed, contributions=contributions, created_at=created_at,
                       undo_data=undo_data, reverts_revision=reversed_action.revision if reversed_action else None,
                       completion_change=group_history.completion_change(
                           plugin, before_state, state, context, puzzle.solution_payload,
                       )))
    group_history.trim_history(db, group.id)
    db.commit()
    publish_state_change(group.id)
    return snapshot(db, group, user)


@router.post('/api/groups/{group_id}/presence')
def update_presence(group_id: str, payload: Presence, request: Request, db: Session = Depends(get_db)):
    group, user = authorized_group(request, db, group_id, lock=True)
    member = member_for(db, group, user)
    writable(group)
    if any(len(key) > 80 for key in payload.entry):
        raise HTTPException(422, 'Cell key too long')
    member.seen_at = now()
    if member.role == 'spectator':
        clear_member_presence(member)
    else:
        member.focus = payload.focus
        member.presence = {**payload.model_dump(mode='json'), 'updated_at': now().timestamp()}
    host_change = maybe_transfer_disconnected_host(db, group)
    db.commit()
    if host_change: publish_state_change(group.id)
    members = presence_members(db, group, user)
    from app.group_presence import publish_from_http
    publish_from_http(group_id, next(m for m in members if m['user_id'] == user.id))
    return {'members': members}


@router.post('/api/groups/{group_id}/teams')
def manage_group_teams(group_id: str, payload: group_teams.TeamChange, request: Request,
                       db: Session = Depends(get_db)):
    """Create, edit, remove or assign teams within one shared puzzle session."""
    user = core().require_api_user(request, db)
    group = group_for(db, group_id, True)
    writable(group)
    if not can_moderate_session(db, group, user):
        raise HTTPException(403, 'Group moderation permission required')
    participants = collaboration_context(db, group)['participants']
    updated = group_teams.apply_change(group.teams, participants, payload)
    if updated != group.teams:
        group.teams = updated
        record_moderation_event(db, group, user, 'teams', {'action': payload.action})
        db.commit()
        publish_state_change(group.id)
    return settings_result(db, group, user)


@router.post('/api/groups/{group_id}/members')
def manage_member(group_id: str, payload: MemberControl, request: Request, db: Session = Depends(get_db)):
    user = core().require_api_user(request, db)
    group = group_for(db, group_id, True); writable(group)
    if not can_moderate_session(db, group, user): raise HTTPException(403, 'Group moderation permission required')
    if payload.user_id == group.host_id: raise HTTPException(400, 'The host cannot be removed')
    identity = ((GroupMember.id == -payload.user_id) & GroupMember.user_id.is_(None)) if payload.user_id < 0 else GroupMember.user_id == payload.user_id
    member = db.scalar(select(GroupMember).where(GroupMember.group_id == group.id, identity))
    if not member: raise HTTPException(404, 'Participant not found')
    if member.user_id == group.host_id:
        raise HTTPException(400, 'The host cannot be removed')
    if payload.action == 'approve':
        if member.status != 'pending': raise HTTPException(400, 'No pending request')
        require_role_slot(db, group, member.role)
        member.status = 'active'
        record_moderation_event(db, group, user, str(payload.user_id), {'action': 'approved', 'role': member.role})
    elif payload.action in {'kick', 'remove'}:
        member.status = 'removed' if payload.action == 'remove' else 'left'
        remove_team_assignment(group, member)
        member.focus = ''; member.presence = None; member.seen_at = None
        record_moderation_event(db, group, user, str(payload.user_id), {
            'action': 'removed' if payload.action == 'remove' else 'kicked',
            'rejoin_blocked': payload.action == 'remove',
        })
    else:
        if member.status != 'active':
            raise HTTPException(409, 'Only active participants can change roles')
        if member.role == payload.action:
            return settings_result(db, group, user)
        require_role_slot(db, group, payload.action)
        member.role = payload.action
        if member.role == 'spectator':
            remove_team_assignment(group, member)
        clear_member_presence(member)
        record_moderation_event(db, group, user, str(payload.user_id), {'action': 'role', 'role': payload.action})
    db.commit()
    publish_state_change(group.id)
    return settings_result(db, group, user)


@router.post('/api/groups/{group_id}/host')
def transfer_host(group_id: str, payload: HostTransfer, request: Request, db: Session = Depends(get_db)):
    user = core().require_api_user(request, db)
    group = group_for(db, group_id, True); writable(group)
    if not can_moderate_session(db, group, user):
        raise HTTPException(403, 'Group moderation permission required')
    if payload.user_id == group.host_id:
        raise HTTPException(422, 'That player is already the host')
    member = db.scalar(select(GroupMember).where(
        GroupMember.group_id == group.id, GroupMember.user_id == payload.user_id
    ))
    target = db.get(User, payload.user_id)
    if not member or member.status != 'active' or member.role != 'player' or not host_capable(target):
        raise HTTPException(422, 'Choose an eligible signed-in participant')
    if member.seen_at is None or (now() - utc(member.seen_at)).total_seconds() >= MEMBER_ONLINE_SECONDS:
        raise HTTPException(409, 'That participant is no longer connected')
    change_host(group, member, reason='voluntary')
    db.commit()
    publish_state_change(group.id)
    return settings_result(db, group, user)


@router.post('/api/groups/{group_id}/leave')
def leave_group(group_id: str, request: Request, db: Session = Depends(get_db)):
    group, user = authorized_group(request, db, group_id, lock=True)
    member = member_for(db, group, user, active=False)
    was_host = not getattr(user, 'is_guest', False) and user.id == group.host_id
    if member.status != 'removed': member.status = 'left'
    remove_team_assignment(group, member)
    member.focus = ''; member.seen_at = None; member.presence = None
    host_change = transfer_after_departure(db, group, user.id, reason='left', connected_only=False) if was_host else None
    db.commit()
    publish_state_change(group.id)
    return {'left': True, 'host_change': host_change}


@router.post('/api/groups/{group_id}/close')
def close_group(group_id: str, request: Request, db: Session = Depends(get_db)):
    user = core().require_api_user(request, db)
    group = group_for(db, group_id, True)
    if not can_moderate_session(db, group, user): raise HTTPException(403, 'Group moderation permission required')
    group.closed = True; db.commit()
    publish_state_change(group.id)
    return settings_result(db, group, user)


@router.post('/api/groups/{group_id}/settings')
def group_settings(group_id: str, payload: GroupOptions, request: Request, db: Session = Depends(get_db)):
    user = core().require_api_user(request, db)
    group = group_for(db, group_id, True); writable(group)
    if not can_moderate_session(db, group, user): raise HTTPException(403, 'Group moderation permission required')
    if payload.allow_guests and (not user.can('groups.guests') or not db.get(User, group.host_id).can('groups.guests')):
        raise HTTPException(403, 'Only an admin host can allow guests')
    if payload.participant_limit and payload.participant_limit < active_role_count(db, group, 'player'):
        raise HTTPException(409, 'Limit is below current player count')
    group.participant_limit = payload.participant_limit; group.approval_required = payload.approval_required
    moderation_changes = {}
    if group.join_locked != payload.join_locked:
        moderation_changes['joining'] = 'locked' if payload.join_locked else 'unlocked'
    if group.edits_paused != payload.edits_paused:
        moderation_changes['edits'] = 'paused' if payload.edits_paused else 'resumed'
    if payload.moderator_undo is not None and group.moderator_undo != payload.moderator_undo:
        group.moderator_undo = payload.moderator_undo
        moderation_changes['moderator_undo'] = 'enabled' if payload.moderator_undo else 'disabled'
    group.public_lobby = payload.public_lobby
    group.join_locked = payload.join_locked
    group.edits_paused = payload.edits_paused
    if payload.allow_spectators is not None and group.allow_spectators != payload.allow_spectators:
        group.allow_spectators = payload.allow_spectators
        moderation_changes['spectators'] = 'enabled' if group.allow_spectators else 'disabled'
        if not group.allow_spectators:
            for member in db.scalars(select(GroupMember).where(
                GroupMember.group_id == group.id, GroupMember.role == 'spectator',
                GroupMember.status.in_(('active', 'pending')),
            )):
                member.status = 'left'
                member.seen_at = None
                clear_member_presence(member)
    group.allow_guests = payload.allow_guests
    update_group_password(group, payload.password, payload.remove_password)
    if not group.allow_guests:
        for member in db.scalars(select(GroupMember).where(GroupMember.group_id == group.id, GroupMember.user_id.is_(None))):
            member.presence = None
            member.seen_at = None
            if member.status != 'removed':
                member.status = 'left'
            remove_team_assignment(group, member)
    puzzle = db.get(Puzzle, group.puzzle_id)
    plugin = get_puzzle_type(puzzle.puzzle_type)
    previous = group.state
    group.state = configure_collaboration(plugin, previous, payload.puzzle_options, puzzle.solution_payload)
    if group.state != previous:
        group.state.pop('_attribution', None)
        group.revision += 1
        group.puzzle_started_revision = group.revision
        group.cell_versions = {k: group.revision for k in set(previous.get('answers', {})) | set(group.state.get('answers', {}))}
    if moderation_changes:
        record_moderation_event(db, group, user, 'session', moderation_changes)
    db.commit()
    publish_state_change(group.id)
    return settings_result(db, group, user)


@router.get('/api/groups/{group_id}/puzzles')
def group_puzzles(group_id: str, request: Request, q: str = '', offset: int = 0, db: Session = Depends(get_db)):
    user = core().require_api_user(request, db)
    group = group_for(db, group_id)
    if not can_moderate_session(db, group, user):
        raise HTTPException(403, 'Only the host can choose puzzles')
    supported = [p.slug for p in list_puzzle_types() if p.collaboration]
    query = select(Puzzle).where(Puzzle.puzzle_type.in_(supported), Puzzle.archived_at.is_(None),
                                (Puzzle.auto_archive_at.is_(None)) | (Puzzle.auto_archive_at > now()))
    if q.strip():
        query = query.where(Puzzle.title.icontains(q.strip()[:160], autoescape=True))
    from app.permissions import can_view
    puzzles = [p for p in db.scalars(query.order_by(Puzzle.created_at.desc(), Puzzle.id)) if puzzle_is_published(p) and can_view(user,p,play=True)]
    puzzles = puzzles[max(0,offset):max(0,offset)+51]
    items = []
    for puzzle in puzzles[:50]:
        locked = False
        try:
            core().require_series_access(db, puzzle, user, group)
        except HTTPException as error:
            if error.status_code != 423:
                raise
            locked = True
        items.append({'id': puzzle.id, 'title': puzzle.title, 'puzzle_type': puzzle.puzzle_type,
                      'difficulty': puzzle.difficulty, 'password_protected': bool(puzzle.access_password_hash),
                      'series_locked': locked,
                      'visited': puzzle.id in (group.puzzle_states or {}) or puzzle.id == group.puzzle_id})
    return {'puzzles': items, 'has_more': len(puzzles) > 50}


@router.post('/api/groups/{group_id}/puzzle')
def move_group(group_id: str, payload: MoveGroup, request: Request, db: Session = Depends(get_db)):
    user = core().require_api_user(request, db)
    group = group_for(db, group_id, True)
    if not can_moderate_session(db, group, user):
        raise HTTPException(403, 'Only the host can move the group')
    writable(group)
    if payload.revision != group.revision:
        raise HTTPException(409, 'Group changed; synchronize before moving')
    puzzle = locked_puzzle(db, payload.puzzle_id)
    if not puzzle_is_published(puzzle):
        raise HTTPException(409, 'Choose a published puzzle')
    core().require_puzzle_access(request, puzzle)
    from app.permissions import can_view
    if not can_view(user, puzzle, play=True): raise HTTPException(403, 'Puzzle access denied')
    core().require_series_access(db, puzzle, user, group)
    if puzzle.archived_at or (puzzle.auto_archive_at and utc(puzzle.auto_archive_at) <= now()):
        raise HTTPException(409, 'Choose an active puzzle')
    plugin = get_puzzle_type(puzzle.puzzle_type)
    if not plugin or not plugin.collaboration:
        raise HTTPException(400, 'This puzzle type does not support Group Solve')
    if puzzle.id == group.puzzle_id:
        return snapshot(db, group, user)
    history = {**(group.puzzle_states or {}), group.puzzle_id: group.state}
    if puzzle.id not in history and len(history) >= 100:
        raise HTTPException(409, 'This group has reached its 100-puzzle limit')
    group.puzzle_states = history
    revisions = {**(group.puzzle_state_revisions or {}), group.puzzle_id: group.revision_number}
    group.puzzle_state_revisions = revisions
    group.revision_number = revisions[puzzle.id] if puzzle.id in revisions else ensure_head(db, puzzle)
    group.puzzle_id = puzzle.id
    group.state = history.get(puzzle.id) or configure_collaboration(plugin, {'answers': {}}, {}, puzzle.solution_payload)
    group.revision += 1
    group.puzzle_started_revision = group.revision
    group.cell_versions = {key: group.revision for key in group.state.get('answers', {})}
    for member in db.scalars(select(GroupMember).where(GroupMember.group_id == group.id)):
        member.focus = ''
        member.presence = None
    db.commit()
    publish_state_change(group.id)
    return snapshot(db, group, user)
