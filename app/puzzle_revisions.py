"""Transactionally capture puzzle edits and protect progress from incompatible changes."""

from copy import deepcopy
import json
import zlib
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import delete, event, func, inspect, insert, literal, or_, select, update

from app.database import SessionLocal
from app.models import (
    GroupSolve, Puzzle, PuzzleCategory, PuzzleGuestLink, PuzzleGuestSession, PuzzleHint,
    PuzzleProgress, PuzzleRevision, PuzzleRevisionProgress, PuzzleTag, WordBank, puzzle_tag_links,
)
from app.permissions import puzzle_is_unlisted, puzzle_publication_state
from app.puzzles import get_puzzle_type

FIELDS = {
    "puzzle_type": "Puzzle type",
    "title": "Title",
    "theme": "Theme",
    "difficulty": "Difficulty",
    "prompt": "Instructions",
    "completion_message": "Completion message",
    "play_payload": "Playable content",
    "solution_payload": "Solution",
    "print_payload": "Print content",
    "puzzle_metadata": "Settings and visibility",
    "category_id": "Category",
    "word_bank_id": "Word bank",
    "source": "Source",
    "publish_at": "Publish time",
    "auto_archive_at": "Auto-archive time",
    "archived_at": "Archive state",
    "public_share_preview": "Public sharing preview",
    "password_protected": "Access password",
    "hints": "Hints",
    "tags": "Tags",
    "module_data": "Module settings",
}
DATES = ("publish_at", "archived_at", "auto_archive_at")
PUBLICATION_METADATA = {"draft", "visibility", "hidden", "offline_disabled",
                        "manual_published_at", "manual_updated_at"}
RESTORE_FIELDS = (
    "puzzle_type", "title", "theme", "difficulty", "prompt", "completion_message",
    "play_payload", "solution_payload", "print_payload", "source",
)
SAFE_DIFF_FIELDS = ("title", "theme", "difficulty", "prompt", "completion_message", "hints")
PUZZLES = Puzzle.__table__


def unpack(revision):
    return json.loads(zlib.decompress(revision.snapshot))


def locked_puzzle(db, puzzle_id):
    puzzle = db.scalar(select(Puzzle).where(Puzzle.id == puzzle_id)
                       .with_for_update().execution_options(populate_existing=True))
    if puzzle is None:
        raise HTTPException(404, "Puzzle not found")
    return puzzle


def set_context(db, editor_id, note=None):
    db.info["puzzle_revision_editor"] = editor_id
    if note is not None:
        db.info["puzzle_revision_note"] = str(note).strip()[:500]


def assert_play_version(puzzle, expected):
    if expected is None and puzzle.play_version == 1:
        return
    if str(expected) != str(puzzle.play_version):
        raise HTTPException(409, "The puzzle changed. Reload it before continuing.")


def select_play_revision(db, puzzle, expected_version, expected_revision):
    assert_play_version(puzzle, expected_version)
    head = ensure_head(db, puzzle)
    if expected_revision is None:
        return head
    try:
        number = int(expected_revision)
    except (TypeError, ValueError):
        raise HTTPException(400, "Invalid puzzle revision.") from None
    if number == 0 and puzzle.play_version == 1:
        number = 1
    if number == head:
        return head
    version = db.scalar(select(PuzzleRevision.play_version).where(
        PuzzleRevision.puzzle_id == puzzle.id, PuzzleRevision.number == number,
    )) if 0 < number < head else None
    if version != puzzle.play_version:
        raise HTTPException(409, "The puzzle changed. Reload it before continuing.")
    return number


def group_revision_compatible(db, group, puzzle):
    if puzzle.play_version == 1:
        return True
    number = (group.revision_number if group.puzzle_id == puzzle.id else
              (group.puzzle_state_revisions or {}).get(puzzle.id))
    if number == puzzle.revision_number:
        return True
    version = db.scalar(select(PuzzleRevision.play_version).where(
        PuzzleRevision.puzzle_id == puzzle.id, PuzzleRevision.number == number,
    )) if number is not None else 1
    return version == puzzle.play_version


def assert_group_version(db, group, puzzle):
    if not group_revision_compatible(db, group, puzzle):
        raise HTTPException(410, "This Group Solve used an earlier version of the puzzle.")


def _row(db, puzzle_id, lock=False):
    query = select(PUZZLES).where(PUZZLES.c.id == puzzle_id)
    return db.execute(query.with_for_update() if lock else query).mappings().one_or_none()


def _snapshot(db, row):
    data = {key: row[key] for key in FIELDS if key in row}
    data["puzzle_metadata"] = {
        key: value for key, value in (data["puzzle_metadata"] or {}).items()
        if key not in {"manual_updated_at", "manual_published_at"}
    }
    for key in DATES:
        value = data[key]
        if value is not None:
            data[key] = (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
    data["password_protected"] = bool(row["access_password_hash"])
    hints = PuzzleHint.__table__
    data["hints"] = list(db.scalars(select(hints.c.text).where(hints.c.puzzle_id == row["id"])
                                    .order_by(hints.c.order, hints.c.id)))
    data["tags"] = sorted(db.scalars(select(puzzle_tag_links.c.tag_id)
                                      .where(puzzle_tag_links.c.puzzle_id == row["id"])))
    plugin = get_puzzle_type(data["puzzle_type"])
    if plugin and plugin.revision_serializer:
        data["module_data"] = plugin.revision_serializer(deepcopy(data))
    return data


def _append(db, row, snapshot, number, play_version, *, editor=None, note="", restored_from=None):
    state = puzzle_publication_state(SimpleNamespace(**row))
    db.execute(insert(PuzzleRevision.__table__).values(
        puzzle_id=row["id"], number=number, play_version=play_version, editor_id=editor,
        state=state, note=note, restored_from=restored_from,
        snapshot=zlib.compress(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode()),
    ))
    db.execute(update(PUZZLES).where(PUZZLES.c.id == row["id"])
               .values(revision_number=number, play_version=play_version))
    instance = db.identity_map.get(db.identity_key(Puzzle, row["id"]))
    if instance is not None:
        db.expire(instance, ["revision_number", "play_version"])


def ensure_head(db, puzzle):
    if puzzle.revision_number:
        return puzzle.revision_number
    row = _row(db, puzzle.id, lock=True)
    if row["revision_number"]:
        return row["revision_number"]
    _append(db, row, _snapshot(db, row), 1, row["play_version"], note="Initial recorded version")
    return 1


def gameplay_compatible(before, after):
    if before["puzzle_type"] != after["puzzle_type"]:
        return False
    plugin = get_puzzle_type(after["puzzle_type"])
    if plugin and plugin.revision_compatible:
        return bool(plugin.revision_compatible(before, after))
    return all(before.get(key) == after.get(key) for key in ("play_payload", "solution_payload", "module_data"))


def revision_changes(before, after):
    changes = []
    for key, label in FIELDS.items():
        old, new = before.get(key), after.get(key)
        if old != new:
            change = {"label": label}
            if key in SAFE_DIFF_FIELDS:
                change.update(before=old, after=new)
            if key == "puzzle_metadata":
                was_unlisted = puzzle_is_unlisted(SimpleNamespace(puzzle_metadata=old))
                is_unlisted = puzzle_is_unlisted(SimpleNamespace(puzzle_metadata=new))
                if was_unlisted != is_unlisted:
                    changes.append({
                        "label": "Visibility",
                        "before": "Unlisted" if was_unlisted else "Public",
                        "after": "Unlisted" if is_unlisted else "Public",
                    })
            changes.append(change)
    plugin = get_puzzle_type(after["puzzle_type"])
    if plugin and plugin.revision_diff and before.get("puzzle_type") == after["puzzle_type"]:
        changes.extend({"label": label} for label in plugin.revision_diff(before, after))
    return changes


def _retire_progress(db, puzzle_id):
    active_group = db.scalar(select(GroupSolve.id).where(
        GroupSolve.closed.is_(False), GroupSolve.expires_at > datetime.now(timezone.utc),
        or_(GroupSolve.puzzle_id == puzzle_id, GroupSolve.puzzle_states[puzzle_id].as_string().is_not(None)),
    ).limit(1))
    if active_group:
        raise HTTPException(409, "Close the active Group Solve session before changing playable content.")
    progress = PuzzleProgress.__table__
    guest = PuzzleGuestSession.__table__
    guest_link = PuzzleGuestLink.__table__
    history = PuzzleRevisionProgress.__table__
    db.execute(insert(history).from_select(
        ["puzzle_id", "revision_number", "user_id", "progress_payload", "updated_at"],
        select(progress.c.puzzle_id, progress.c.revision_number, progress.c.user_id,
               progress.c.progress_payload, progress.c.updated_at).where(progress.c.puzzle_id == puzzle_id),
    ))
    db.execute(delete(progress).where(progress.c.puzzle_id == puzzle_id))
    guests = guest.c.link_id.in_(select(guest_link.c.id).where(guest_link.c.puzzle_id == puzzle_id))
    db.execute(insert(history).from_select(
        ["puzzle_id", "revision_number", "guest_session_id", "progress_payload", "updated_at"],
        select(literal(puzzle_id), guest.c.revision_number, guest.c.id, guest.c.progress_payload,
               func.coalesce(guest.c.last_seen_at, guest.c.created_at))
        .where(guests, guest.c.progress_payload.is_not(None)),
    ))
    db.execute(update(guest).where(guests).values(progress_payload={}, revision_number=None))


def _candidates(db):
    ids = set()
    for obj in (*db.new, *db.dirty, *db.deleted):
        if isinstance(obj, Puzzle) and obj not in db.deleted:
            state = inspect(obj)
            if obj in db.new or any(state.attrs[key].history.has_changes() for key in (
                *RESTORE_FIELDS, *DATES, "puzzle_metadata", "category", "category_id", "tags",
                "word_bank", "word_bank_id", "hints", "access_password_hash", "public_share_preview",
            )):
                ids.add(obj.id)
        elif isinstance(obj, PuzzleHint):
            ids.add(obj.puzzle_id or (obj.puzzle and obj.puzzle.id))
    return ids - {None} - {obj.id for obj in db.deleted if isinstance(obj, Puzzle)}


@event.listens_for(SessionLocal, "before_flush")
def _capture_before_flush(db, *_):
    for puzzle in (item for item in db.deleted if isinstance(item, Puzzle)):
        # SQLite hosts may run without foreign key enforcement.
        for model in (PuzzleRevisionProgress, PuzzleRevision):
            table = model.__table__
            db.execute(delete(table).where(table.c.puzzle_id == puzzle.id))
    pending = db.info.setdefault("puzzle_revision_pending", {})
    for puzzle_id in sorted(_candidates(db) - pending.keys()):
        row = _row(db, puzzle_id, lock=True)
        pending[puzzle_id] = (row, _snapshot(db, row) if row is not None else None)


@event.listens_for(SessionLocal, "before_commit")
def _record_revisions(db):
    if not db.info.get("puzzle_revision_pending") and not _candidates(db):
        return
    db.flush()
    pending = db.info.pop("puzzle_revision_pending", {})
    restored = db.info.pop("puzzle_revision_restore", {})
    for puzzle_id, (old_row, before) in pending.items():
        row = _row(db, puzzle_id)
        if row is None:
            continue
        after = _snapshot(db, row)
        changed_password = old_row is not None and old_row["access_password_hash"] != row["access_password_hash"]
        if before == after and not changed_password and puzzle_id not in restored:
            continue
        number, play_version = row["revision_number"], row["play_version"]
        if before is not None and number == 0:
            _append(db, old_row, before, 1, play_version, note="Version before first recorded edit")
            number = 1
        if before is not None and not gameplay_compatible(before, after):
            _retire_progress(db, puzzle_id)
            play_version += 1
        note = db.info.get("puzzle_revision_note", "")
        if changed_password and before["password_protected"] == after["password_protected"]:
            note = ("Access password changed. " + note).strip()[:500]
        _append(
            db, row, after, number + 1, play_version,
            editor=db.info.get("puzzle_revision_editor", row["created_by_id"] if before is None else None),
            note=note, restored_from=restored.get(puzzle_id),
        )


@event.listens_for(SessionLocal, "after_rollback")
def _clear_pending(db):
    db.info.pop("puzzle_revision_pending", None)
    db.info.pop("puzzle_revision_restore", None)
    db.info.pop("puzzle_revision_note", None)


@event.listens_for(SessionLocal, "after_commit")
def _clear_note(db):
    db.info.pop("puzzle_revision_note", None)


def restore(db, puzzle, revision, editor_id, note):
    data = unpack(revision)
    if get_puzzle_type(data["puzzle_type"]) is None:
        raise HTTPException(409, "Install the puzzle module before restoring this revision.")
    for key in RESTORE_FIELDS:
        setattr(puzzle, key, data[key])
    metadata = {key: value for key, value in data["puzzle_metadata"].items() if key not in PUBLICATION_METADATA}
    metadata.update({key: value for key, value in (puzzle.puzzle_metadata or {}).items() if key in PUBLICATION_METADATA})
    puzzle.puzzle_metadata = metadata
    puzzle.category = db.get(PuzzleCategory, data["category_id"]) if data["category_id"] else None
    puzzle.word_bank = db.get(WordBank, data["word_bank_id"]) if data["word_bank_id"] else None
    puzzle.tags = list(db.scalars(select(PuzzleTag).where(PuzzleTag.id.in_(data["tags"]))))
    puzzle.hints = [PuzzleHint(order=index, text=hint) for index, hint in enumerate(data["hints"], 1)]
    set_context(db, editor_id, note)
    db.info.setdefault("puzzle_revision_restore", {})[puzzle.id] = revision.number
    pending = db.info.setdefault("puzzle_revision_pending", {})
    if puzzle.id not in pending:
        row = _row(db, puzzle.id, lock=True)
        pending[puzzle.id] = (row, _snapshot(db, row))
