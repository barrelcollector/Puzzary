"""Core reward definitions, personal earning, and one-time presentation."""
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.database import get_db
from app.library_thumbnails import MAX_ARTWORK_BYTES, thumbnail, thumbnail_version
from app.models import (
    CompletionReward, EarnedReward, Puzzle, PuzzleCollection, PuzzleCollectionEntry,
    PuzzleSeries, PuzzleSeriesEntry, User,
)
from app.permissions import can_view, puzzle_is_published, require_owned, utc_datetime
from app.puzzle_collections import can_open, eligible_puzzle
from app.puzzles import get_puzzle_type
from app.web_errors import WebFormError

router = APIRouter()
Scope = Literal["puzzle", "series", "collection"]
TARGETS = {"puzzle": Puzzle, "series": PuzzleSeries, "collection": PuzzleCollection}
PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def core():
    from app import main
    return main


def published(puzzle, now):
    if puzzle is None or not puzzle_is_published(puzzle) or get_puzzle_type(puzzle.puzzle_type) is None:
        return False
    deadline = utc_datetime(puzzle.auto_archive_at)
    return deadline is None or deadline > now


def required_puzzles(item, scope, user, now):
    if scope == "collection":
        return [entry.puzzle for entry in item.entries if eligible_puzzle(user, entry.puzzle, now)]
    return [entry.puzzle for entry in item.entries if published(entry.puzzle, now)]


def target(db, scope, scope_id):
    return db.get(TARGETS[scope], scope_id)


def configured():
    return or_(CompletionReward.message != "", CompletionReward.image.is_not(None))


def award(db, puzzle, user):
    """Called only after a successful personal solve. The caller commits progress and awards together."""
    if user is None or getattr(user, "is_guest", False) or not user.is_active:
        return False
    now = datetime.now(timezone.utc)
    if not can_view(user, puzzle, play=True) or not published(puzzle, now):
        return False
    candidates = list(db.execute(select(CompletionReward.scope, CompletionReward.scope_id).where(
        configured(),
        or_(
            and_(CompletionReward.scope == "puzzle", CompletionReward.scope_id == puzzle.id),
            and_(CompletionReward.scope == "series", CompletionReward.scope_id.in_(
                select(PuzzleSeriesEntry.series_id).where(PuzzleSeriesEntry.puzzle_id == puzzle.id),
            )),
            and_(CompletionReward.scope == "collection", CompletionReward.scope_id.in_(
                select(PuzzleCollectionEntry.collection_id).where(PuzzleCollectionEntry.puzzle_id == puzzle.id),
            )),
        ),
    )))
    if not candidates:
        return False

    # Serialize simultaneous final solves by one user before checking other members' progress.
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    db.flush()
    earned = set(db.execute(select(EarnedReward.scope, EarnedReward.scope_id).where(EarnedReward.user_id == user.id)))
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    new_award = False
    completed = {puzzle.id: True}
    for scope, identity in candidates:
        if (scope, identity) in earned:
            continue
        if scope != "puzzle":
            item = target(db, scope, identity)
            if item is None or (scope == "series" and item.archived_at is not None):
                continue
            if scope == "collection" and not can_open(user, item):
                continue
            required = required_puzzles(item, scope, user, now)
            if not any(member.id == puzzle.id for member in required):
                continue
            for member in required:
                if member.id not in completed:
                    completed[member.id] = core().puzzle_progress_complete(db, member, user)
            if not all(completed[member.id] for member in required):
                continue
        result = db.scalar(insert(EarnedReward).values(
            id=uuid4().hex, user_id=user.id, scope=scope, scope_id=identity,
        ).on_conflict_do_nothing(index_elements=["user_id", "scope", "scope_id"]).returning(EarnedReward.id))
        new_award |= result is not None
    return new_award


def accessible(db, request, user, receipt):
    item = target(db, receipt.scope, receipt.scope_id)
    if item is None:
        return None
    now = datetime.now(timezone.utc)
    if receipt.scope == "collection":
        return item if can_open(user, item) else None
    if receipt.scope == "puzzle":
        return item if (
            published(item, now) and can_view(user, item, play=True) and core().puzzle_access_granted(request, item)
        ) else None
    if item.archived_at is not None:
        return None
    return item if any(
        can_view(user, puzzle, play=True) and core().puzzle_access_granted(request, puzzle)
        for puzzle in required_puzzles(item, "series", user, now)
    ) else None


def reward_rows(db, request, user, *, pending=False):
    query = select(
        EarnedReward, CompletionReward.message, CompletionReward.alt_text,
        CompletionReward.image.is_not(None).label("has_image"),
    ).join(CompletionReward, and_(
        CompletionReward.scope == EarnedReward.scope, CompletionReward.scope_id == EarnedReward.scope_id,
    )).where(EarnedReward.user_id == user.id, configured())
    if pending:
        query = query.where(EarnedReward.revealed_at.is_(None))
    query = query.order_by(EarnedReward.earned_at.desc(), EarnedReward.scope, EarnedReward.id)
    rewards = []
    for receipt, message, alt, has_image in db.execute(query):
        item = accessible(db, request, user, receipt)
        if item is None:
            continue
        rewards.append({
            "id": receipt.id, "scope": receipt.scope, "title": item.title, "message": message,
            "alt_text": alt, "image_url": f"/rewards/{receipt.id}/image" if has_image else None,
        })
    return rewards


def editor(db, user, scope, scope_id):
    item = target(db, scope, scope_id)
    if item is None:
        raise HTTPException(404, "Reward source not found")
    require_owned(user, "puzzles", "metadata", item.created_by_id)
    return item, db.get(CompletionReward, (scope, scope_id))


@router.get("/admin/rewards/{scope}/{scope_id}")
def edit_completion_reward(scope: Scope, scope_id: str, request: Request, db=Depends(get_db)):
    app = core()
    user = app.require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    item, reward = editor(db, user, scope, scope_id)
    back = {"puzzle": f"/admin/puzzles/{scope_id}/edit", "series": f"/admin/series/{scope_id}",
            "collection": f"/collections/{scope_id}/edit"}[scope]
    return app.templates.TemplateResponse(request, "reward_edit.html", {
        "current_user": user, "item": item, "reward": reward, "scope": scope, "back": back,
        "csrf": app.native_auth.csrf_token(request),
    }, headers=PRIVATE)


@router.post("/admin/rewards/{scope}/{scope_id}")
def save_completion_reward(scope: Scope, scope_id: str, request: Request, csrf: str = Form(""),
                           message: str = Form("", max_length=2000), alt_text: str = Form("", max_length=250),
                           remove_image: bool = Form(False), action: Literal["save", "clear"] = Form("save"),
                           image: UploadFile | None = File(None), db=Depends(get_db)):
    app = core()
    user = app.require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    app.native_auth.require_csrf(request, csrf)
    _, reward = editor(db, user, scope, scope_id)
    artwork = None if remove_image or reward is None else reward.image
    if action == "clear":
        message, alt_text, artwork = "", "", None
    elif image is not None and image.filename:
        raw = image.file.read(MAX_ARTWORK_BYTES + 1)
        artwork = thumbnail(raw, thumbnail_version(raw)) if len(raw) <= MAX_ARTWORK_BYTES else None
        if artwork is None:
            raise WebFormError("Choose a PNG, JPEG, or WebP up to 8 MB and 16 megapixels.", field="image")
    if artwork is not None and not alt_text.strip():
        raise WebFormError("Describe the reward image for players who cannot see it.", field="alt_text")
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    values = {"message": message.strip(), "image": artwork, "alt_text": alt_text.strip() if artwork else ""}
    db.execute(insert(CompletionReward).values(scope=scope, scope_id=scope_id, **values)
               .on_conflict_do_update(index_elements=["scope", "scope_id"], set_=values))
    app.audit(db, user, "completion_reward", scope_id, "reward.updated", {}, {"scope": scope})
    db.commit()
    return RedirectResponse(str(request.url.path), 303)


@router.get("/admin/rewards/{scope}/{scope_id}/image")
def preview_reward_image(scope: Scope, scope_id: str, request: Request, db=Depends(get_db)):
    user = core().require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    _, reward = editor(db, user, scope, scope_id)
    return image_response(reward)


def image_response(reward):
    if reward is None or reward.image is None:
        raise HTTPException(404, "Reward image not found", headers=PRIVATE)
    return Response(reward.image, media_type="image/webp", headers=PRIVATE)


@router.get("/rewards")
def reward_gallery(request: Request, db=Depends(get_db)):
    app = core()
    user = app.require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    return app.templates.TemplateResponse(request, "rewards.html", {
        "current_user": user, "rewards": reward_rows(db, request, user),
    }, headers=PRIVATE)


@router.get("/api/rewards", tags=["Rewards"])
def api_rewards(request: Request, response: Response, db=Depends(get_db)):
    user = core().require_api_user(request, db)
    response.headers.update(PRIVATE)
    return {"rewards": reward_rows(db, request, user)}


@router.get("/rewards/{reward_id}/image")
def earned_reward_image(reward_id: str, request: Request, db=Depends(get_db)):
    app = core()
    user = app.api_user_from_token(request, db) if app.api_token_from_request(request) else app.current_user(request, db)
    if user is None or not user.can("library.view") or (app.api_token_from_request(request) and not user.can("api.use")):
        raise HTTPException(404, "Reward image not found", headers=PRIVATE)
    receipt = db.get(EarnedReward, reward_id)
    if receipt is None or receipt.user_id != user.id or accessible(db, request, user, receipt) is None:
        raise HTTPException(404, "Reward image not found", headers=PRIVATE)
    return image_response(db.get(CompletionReward, (receipt.scope, receipt.scope_id)))


@router.post("/web/rewards/reveal")
def reveal_rewards(request: Request, response: Response, csrf: str = Form(""), db=Depends(get_db)):
    app = core()
    user = app.require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        raise HTTPException(401, "Sign in to view rewards")
    app.native_auth.require_csrf(request, csrf)
    rows = reward_rows(db, request, user, pending=True)
    claimed = set()
    if rows:
        claimed = set(db.scalars(update(EarnedReward).where(
            EarnedReward.id.in_([row["id"] for row in rows]), EarnedReward.revealed_at.is_(None),
            EarnedReward.user_id == user.id,
        ).values(revealed_at=datetime.now(timezone.utc)).returning(EarnedReward.id)))
        db.commit()
    response.headers.update(PRIVATE)
    return {"rewards": [row for row in rows if row["id"] in claimed]}
