"""Curated membership, visibility, and account bookmarks."""
from datetime import datetime, timezone
from typing import Literal
import unicodedata
import uuid

from fastapi import HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer, load_only, selectinload
from sqlalchemy.orm.exc import StaleDataError

from app.library_thumbnails import MAX_ARTWORK_BYTES, thumbnail, thumbnail_version
from app.models import Puzzle, PuzzleCollection, PuzzleCollectionEntry, PuzzleTag, User, collection_bookmarks
from app.permissions import audit, can_discover, can_owned, utc_datetime
from app.puzzles import get_puzzle_type, list_puzzle_types
from app.web_errors import WebFormError


Visibility = Literal["public", "unlisted", "restricted"]
CollectionFilter = Literal["discover", "shared", "bookmarked", "managed"]
EntryAction = Literal["up", "down", "remove"]
PAGE_SIZE = 24
MAX_ENTRIES = 100


class CollectionSettings(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=2000)
    visibility: Visibility = "restricted"
    tag_ids: list[int] = Field(default_factory=list, max_length=30)
    viewers: list[str] = Field(default_factory=list, max_length=100)


class CollectionEntryInput(BaseModel):
    puzzle_id: str = Field(min_length=1, max_length=26)


class CollectionEntryEdit(BaseModel):
    action: EntryAction


def can_create(user):
    return user.can("puzzles.metadata.own") or user.can("puzzles.metadata.any")


def can_manage(user, collection):
    return can_owned(user, "puzzles", "metadata", collection.created_by_id)


def can_open(user, collection):
    return collection.visibility != "restricted" or can_manage(user, collection) or (
        collection.created_by_id == user.id or any(viewer.id == user.id for viewer in collection.viewers)
    )


def collection_for(db, user, collection_id, *, manage=False):
    collection = db.get(PuzzleCollection, collection_id)
    if collection is None or not can_open(user, collection):
        raise HTTPException(404, "Collection not found")
    if manage and not can_manage(user, collection):
        raise HTTPException(403, "Collection management permission required")
    return collection


def list_collections(db, user, *, q="", tag="", scope="discover", offset=0):
    bookmarked = select(collection_bookmarks.c.collection_id).where(collection_bookmarks.c.user_id == user.id)
    query = select(PuzzleCollection, PuzzleCollection.cover_image.is_not(None).label("has_cover")).options(
        selectinload(PuzzleCollection.tags), selectinload(PuzzleCollection.creator),
    )
    if scope == "bookmarked":
        query = query.where(PuzzleCollection.id.in_(bookmarked))
        if not user.can("puzzles.metadata.any"):
            query = query.where(or_(
                PuzzleCollection.visibility != "restricted", PuzzleCollection.created_by_id == user.id,
                PuzzleCollection.viewers.any(User.id == user.id),
            ))
    elif scope == "shared":
        query = query.where(PuzzleCollection.visibility == "restricted",
                            PuzzleCollection.viewers.any(User.id == user.id))
    elif scope == "managed":
        if not user.can("puzzles.metadata.any"):
            query = query.where(PuzzleCollection.created_by_id == user.id)
    else:
        query = query.where(PuzzleCollection.visibility == "public")
    if q:
        query = query.where(or_(
            PuzzleCollection.title.icontains(q, autoescape=True),
            PuzzleCollection.description.icontains(q, autoescape=True),
            PuzzleCollection.tags.any(PuzzleTag.name.icontains(q, autoescape=True)),
        ))
    if tag:
        query = query.where(PuzzleCollection.tags.any(PuzzleTag.slug == tag))
    rows = db.execute(query.order_by(func.lower(PuzzleCollection.title), PuzzleCollection.id)
                      .offset(offset).limit(PAGE_SIZE + 1)).all()
    return [summary(item, has_cover) for item, has_cover in rows[:PAGE_SIZE]], len(rows) > PAGE_SIZE


def summary(collection, has_cover):
    url = f"/collections/{collection.id}"
    return {
        "id": collection.id, "title": collection.title, "description": collection.description,
        "visibility": collection.visibility, "owner": collection.creator.display_name,
        "tags": [{"id": tag.id, "name": tag.name, "slug": tag.slug} for tag in collection.tags],
        "url": url, "cover_url": f"{url}/cover" if has_cover else None,
    }


def has_cover(db, item):
    return bool(db.scalar(select(PuzzleCollection.cover_image.is_not(None)).where(PuzzleCollection.id == item.id)))


def is_bookmarked(db, item, user):
    return db.scalar(select(collection_bookmarks.c.user_id).where(
        collection_bookmarks.c.collection_id == item.id, collection_bookmarks.c.user_id == user.id,
    )) is not None


def set_bookmark(db, item, user, saved):
    if saved:
        insert = postgres_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        db.execute(insert(collection_bookmarks).values(collection_id=item.id, user_id=user.id).on_conflict_do_nothing())
    else:
        db.execute(delete(collection_bookmarks).where(
            collection_bookmarks.c.collection_id == item.id, collection_bookmarks.c.user_id == user.id,
        ))
    commit(db)


def eligible_puzzle(user, puzzle, now):
    if puzzle is None or not can_discover(user, puzzle) or puzzle.access_password_hash:
        return False
    deadline = utc_datetime(puzzle.auto_archive_at)
    return (deadline is None or now < deadline) and get_puzzle_type(puzzle.puzzle_type) is not None


def eligible_entries(db, item, user, metadata_option):
    entries = item.entries
    if not entries:
        return []
    puzzles = db.scalars(select(Puzzle).where(Puzzle.id.in_([entry.puzzle_id for entry in entries])).options(
        metadata_option, defer(Puzzle.play_payload), defer(Puzzle.print_payload), defer(Puzzle.solution_payload),
    ))
    now = datetime.now(timezone.utc)
    visible = {puzzle.id: puzzle for puzzle in puzzles if eligible_puzzle(user, puzzle, now)}
    return [(entry, visible[entry.puzzle_id]) for entry in entries if entry.puzzle_id in visible]


def puzzle_choices(db, item, q, offset=0):
    now = datetime.now(timezone.utc)
    metadata = Puzzle.puzzle_metadata
    query = select(Puzzle.id, Puzzle.title, Puzzle.puzzle_type).where(
        Puzzle.archived_at.is_(None),
        or_(Puzzle.publish_at.is_(None), Puzzle.publish_at <= now),
        or_(Puzzle.auto_archive_at.is_(None), Puzzle.auto_archive_at > now),
        or_(Puzzle.access_password_hash.is_(None), Puzzle.access_password_hash == ""),
        func.coalesce(metadata["draft"].as_boolean(), False).is_(False),
        func.coalesce(metadata["hidden"].as_boolean(), False).is_(False),
        func.lower(func.coalesce(metadata["visibility"].as_string(), "")).not_in(("hidden", "unlisted", "private")),
        Puzzle.puzzle_type.in_([module.slug for module in list_puzzle_types()]),
        Puzzle.id.not_in(select(PuzzleCollectionEntry.puzzle_id).where(PuzzleCollectionEntry.collection_id == item.id)),
    )
    if q:
        query = query.where(or_(Puzzle.title.icontains(q, autoescape=True), Puzzle.id == q,
                                Puzzle.puzzle_type.icontains(q, autoescape=True)))
    rows = db.execute(query.order_by(func.lower(Puzzle.title), Puzzle.id).offset(offset).limit(PAGE_SIZE + 1)).all()
    return [dict(row._mapping) for row in rows[:PAGE_SIZE]], len(rows) > PAGE_SIZE


def collection_settings(db, user, settings, item=None):
    if item is None and not can_create(user):
        raise HTTPException(403, "Puzzle metadata permission required")
    title = settings.title.strip()
    if not title:
        raise WebFormError("Enter a collection name.", field="title")
    tag_ids = set(settings.tag_ids)
    tags = list(db.scalars(select(PuzzleTag).where(PuzzleTag.id.in_(tag_ids)))) if tag_ids else []
    if len(tags) != len(tag_ids):
        raise WebFormError("One or more selected tags are unavailable.", field="tag_ids")
    viewers = []
    names = {name.strip() for name in settings.viewers if name.strip()}
    if names and settings.visibility != "restricted":
        raise WebFormError("Choose Restricted to grant access to specific accounts.", field="viewers")
    if names:
        normalized = {name: normalize_name(name) for name in names}
        rows = db.scalars(select(User).where(User.is_active.is_(True), or_(
            User.display_name.in_(names), User.display_name_normalized.in_(normalized.values()),
        )))
        matches = list(rows)
        by_exact_name = {viewer.display_name: viewer for viewer in matches}
        by_normalized_name = {viewer.display_name_normalized: viewer for viewer in matches}
        selected = [by_exact_name.get(name) or by_normalized_name.get(key) for name, key in normalized.items()]
        if any(viewer is None for viewer in selected):
            raise WebFormError("One or more viewer account names were not found.", field="viewers")
        viewers = list({viewer.id: viewer for viewer in selected}.values())

    if item is None:
        item = PuzzleCollection(id=uuid.uuid4().hex[:24], created_by_id=user.id)
        db.add(item)
        action = "created"
    else:
        item.revision += 1
        action = "updated"
    item.title, item.description, item.visibility = title, settings.description.strip(), settings.visibility
    item.tags = tags
    item.viewers = [viewer for viewer in viewers if viewer.id != item.created_by_id]
    audit(db, user, "puzzle_collection", item.id, f"collection.{action}", {}, {"visibility": item.visibility})
    commit(db)
    return item


def normalize_name(name):
    return unicodedata.normalize("NFKC", name).casefold()


def change_entry(db, user, item, identity, action):
    entries = list(item.entries)
    if action == "add":
        puzzle = db.get(Puzzle, identity, options=[load_only(
            Puzzle.puzzle_type, Puzzle.puzzle_metadata, Puzzle.publish_at, Puzzle.archived_at,
            Puzzle.auto_archive_at, Puzzle.access_password_hash,
        )])
        if not eligible_puzzle(user, puzzle, datetime.now(timezone.utc)):
            raise HTTPException(404, "Eligible puzzle not found")
        if any(entry.puzzle_id == identity for entry in entries):
            raise WebFormError("This puzzle is already in the collection.", status_code=409)
        if len(entries) >= MAX_ENTRIES:
            raise WebFormError(f"A collection can hold up to {MAX_ENTRIES} puzzles.")
        item.entries.append(PuzzleCollectionEntry(puzzle_id=identity, position=max((entry.position for entry in entries), default=-1) + 1))
    else:
        index = next((i for i, entry in enumerate(entries) if entry.id == identity), None)
        if index is None:
            raise HTTPException(404, "Collection entry not found")
        if action == "remove":
            item.entries.remove(entries.pop(index))
        else:
            target = index + (-1 if action == "up" else 1)
            if target < 0 or target >= len(entries):
                return
            entries[index], entries[target] = entries[target], entries[index]
        for position, entry in enumerate(entries):
            entry.position = position
    item.revision += 1
    audit(db, user, "puzzle_collection", item.id, f"collection.entry_{action}", {}, {})
    commit(db)


def set_cover(db, user, item, upload: UploadFile | None):
    image = None
    if upload is not None:
        artwork = upload.file.read(MAX_ARTWORK_BYTES + 1)
        if len(artwork) > MAX_ARTWORK_BYTES:
            raise WebFormError("Choose an image no larger than 8 MB.", field="image", status_code=413)
        image = thumbnail(artwork, thumbnail_version(artwork))
        if image is None:
            raise WebFormError("Choose a valid PNG, JPEG, or WebP image with at most 16 megapixels.", field="image")
    item.cover_image = image
    audit(db, user, "puzzle_collection", item.id, "collection.cover_updated", {}, {"has_cover": image is not None})
    commit(db)


def remove_collection(db, user, item):
    audit(db, user, "puzzle_collection", item.id, "collection.deleted", {}, {})
    db.delete(item)
    commit(db)


def commit(db):
    try:
        db.commit()
    except (StaleDataError, IntegrityError) as error:
        db.rollback()
        raise WebFormError("The collection changed. Reload the page and try again.", status_code=409) from error
