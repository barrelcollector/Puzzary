"""Selection and account intent for the existing Offline Mode downloader."""
from collections import defaultdict
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import defer, selectinload

from app.database import get_db
from app.models import (
    OfflineDownloadPin, OfflineDownloadRule, Puzzle, PuzzleCollection, PuzzleCollectionEntry,
    PuzzleSeries, PuzzleSeriesEntry, User, collection_bookmarks,
)

router = APIRouter(prefix="/api/offline/downloads", tags=["Offline downloads"])
MAX_RULES = 20
Identity = Annotated[str, Field(min_length=1, max_length=80)]
FieldName = Literal["type", "series", "collection", "creator", "title", "tag", "difficulty", "theme"]
EXACT = {"is", "is_not", "in", "not_in"}
TEXT = {"contains", "does_not_contain", "starts_with"}
EMPTY = {"is_empty", "is_not_empty"}
TEXT_FIELDS = {"title", "theme", "difficulty"}


class SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QueryNode(SettingsModel):
    op: Literal["condition", "all", "any", "not"]
    field: FieldName | None = None
    comparison: str | None = None
    values: list[Identity] = Field(default_factory=list, max_length=60)
    children: list["QueryNode"] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def valid_node(self):
        if self.op != "condition":
            if self.field or self.comparison or self.values or not self.children or (self.op == "not" and len(self.children) != 1):
                raise ValueError("Use one child for NOT and at least one for AND or OR")
            return self
        if self.children or not self.field:
            raise ValueError("Select a condition field")
        allowed = EXACT | EMPTY | (TEXT if self.field in TEXT_FIELDS else set())
        if self.comparison not in allowed:
            raise ValueError("The comparison is unsupported for this field")
        self.values = [value.strip() for value in self.values]
        if (any(not value for value in self.values)
            or (self.comparison in EMPTY and self.values)
            or (self.comparison in {"in", "not_in"} and not self.values)
            or (self.comparison in (EXACT | TEXT) - {"in", "not_in"} and len(self.values) != 1)):
            raise ValueError("Enter the required values for this comparison")
        return self

    def matches(self, fields):
        if self.op == "all":
            return all(child.matches(fields) for child in self.children)
        if self.op == "any":
            return any(child.matches(fields) for child in self.children)
        if self.op == "not":
            return not self.children[0].matches(fields)
        actual = fields[self.field]
        wanted = self.values
        if self.field in TEXT_FIELDS:
            actual = {value.casefold() for value in actual}
            wanted = [value.casefold() for value in wanted]
        if self.comparison in EXACT:
            found = not actual.isdisjoint(wanted)
            return not found if self.comparison in {"is_not", "not_in"} else found
        if self.comparison in EMPTY:
            return bool(actual) == (self.comparison == "is_not_empty")
        if self.comparison == "starts_with":
            return any(value.startswith(wanted[0]) for value in actual)
        found = any(wanted[0] in value for value in actual)
        return not found if self.comparison == "does_not_contain" else found


class SimpleFilters(SettingsModel):
    types: set[Identity] = Field(default_factory=set, max_length=60)
    series: set[Identity] = Field(default_factory=set, max_length=60)
    collections: set[Identity] = Field(default_factory=set, max_length=60)
    standalone: bool = False

    def matches(self, fields, standalone):
        return bool(
            self.types & fields["type"] or self.series & fields["series"]
            or self.collections & fields["collection"] or (self.standalone and standalone)
        )


class Rule(SettingsModel):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    enabled: bool = True
    mode: Literal["simple", "advanced"] = "simple"
    simple: SimpleFilters = Field(default_factory=SimpleFilters)
    advanced: QueryNode | None = None

    @model_validator(mode="after")
    def valid_rule(self):
        self.name = self.name.strip()
        if not self.name or (self.mode == "advanced" and self.advanced is None):
            raise ValueError("Provide a rule name and a query for Advanced mode")
        pending = [(self.advanced, 1)] if self.advanced else []
        count = 0
        while pending:
            node, depth = pending.pop()
            count += 1
            if count > 40 or depth > 5:
                raise ValueError("Use at most 40 conditions and groups, nested at most five levels")
            pending.extend((child, depth + 1) for child in node.children)
        return self

    def matches(self, fields, standalone):
        if self.mode == "simple":
            return self.simple.matches(fields, standalone)
        return self.advanced.matches(fields)


class DeviceRule(Rule):
    id: UUID


class Enabled(SettingsModel):
    enabled: bool


class Pins(SettingsModel):
    puzzle_ids: set[Annotated[str, Field(min_length=1, max_length=26)]] = Field(max_length=100)
    marked: bool = True


class Selection(SettingsModel):
    rules: list[DeviceRule] = Field(default_factory=list, max_length=MAX_RULES)
    exclude: set[Identity] = Field(default_factory=set, max_length=1000)
    pins: set[Identity] = Field(default_factory=set, max_length=100)
    limit: int = Field(default=20, ge=1, le=100)
    preview_counts: bool = False


def core():
    from app import main
    return main


def principal(request, response, db, *, write=False):
    app = core()
    token = app.api_token_from_request(request)
    user = app.api_user_from_token(request, db) if token else app.current_user(request, db)
    if user is None:
        raise HTTPException(401, "Sign in or provide an API token")
    app.authorize_request(request, db, user)
    if token:
        app.require_permission(user, "api.use")
    elif write:
        app.native_auth.require_csrf(request, request.headers.get("X-Puzzary-CSRF"))
    response.headers["Cache-Control"] = "private, no-store"
    return user


def offline_eligible(db, puzzle, user):
    app = core()
    if not app.offline_puzzle_eligibility(puzzle, user)[0]:
        return False
    if not app.template_exists(f"puzzle_types/{puzzle.puzzle_type}.html"):
        return False
    if any(entry.series.require_previous and entry.series.archived_at is None for entry in puzzle.series_entries):
        try:
            app.require_series_access(db, puzzle, user)
        except HTTPException as error:
            if error.status_code != 423:
                raise
            return False
    return True


def catalog(db, user, puzzle_ids=None):
    app = core()
    types = {kind.slug: kind.label for kind in app.list_puzzle_types()}
    collection_visibility = [
        PuzzleCollection.visibility == "public",
        PuzzleCollection.created_by_id == user.id,
        PuzzleCollection.viewers.any(User.id == user.id),
        (PuzzleCollection.visibility == "unlisted") & PuzzleCollection.id.in_(
            select(collection_bookmarks.c.collection_id).where(collection_bookmarks.c.user_id == user.id)
        ),
    ]
    if user.can("puzzles.metadata.any"):
        collection_visibility.append(PuzzleCollection.visibility == "restricted")
    collections = dict(db.execute(select(PuzzleCollection.id, PuzzleCollection.title)
                                  .where(or_(*collection_visibility))).all())
    series = dict(db.execute(select(PuzzleSeries.id, PuzzleSeries.title).where(
        PuzzleSeries.archived_at.is_(None),
        or_(PuzzleSeries.created_by_id == user.id, PuzzleSeries.public_share_preview.is_(True)),
    )).all())
    options = {"type": types, "series": series, "collection": collections, "creator": {}, "tag": {}}
    query = select(Puzzle).where(
        Puzzle.puzzle_type.in_(types), Puzzle.archived_at.is_(None), Puzzle.access_password_hash.is_(None),
        or_(Puzzle.publish_at.is_(None), Puzzle.publish_at <= app.utcnow()),
    ).options(
        defer(Puzzle.print_payload), defer(Puzzle.play_payload), defer(Puzzle.solution_payload),
        selectinload(Puzzle.tags), selectinload(Puzzle.creator),
        selectinload(Puzzle.series_entries).selectinload(PuzzleSeriesEntry.series),
        selectinload(Puzzle.collection_entries),
    ).order_by(Puzzle.created_at.desc(), Puzzle.id)
    if puzzle_ids is not None:
        query = query.where(Puzzle.id.in_(puzzle_ids))
    candidates = []
    for puzzle in db.scalars(query):
        if not offline_eligible(db, puzzle, user):
            continue
        active_series = {entry.series_id: entry.series.title for entry in puzzle.series_entries
                         if entry.series.archived_at is None}
        series.update(active_series)
        creator = str(puzzle.created_by_id) if puzzle.creator and not puzzle.creator.is_deleted else ""
        if creator:
            options["creator"][creator] = puzzle.creator.display_name
        tags = {str(tag.id): tag.name for tag in puzzle.tags}
        options["tag"].update(tags)
        fields = {
            "type": {puzzle.puzzle_type}, "title": {puzzle.title},
            "series": set(active_series),
            "collection": {entry.collection_id for entry in puzzle.collection_entries if entry.collection_id in collections},
            "creator": {creator} if creator else set(), "tag": set(tags),
            "difficulty": {puzzle.difficulty} if puzzle.difficulty else set(),
            "theme": {puzzle.theme} if puzzle.theme else set(),
        }
        candidates.append((puzzle, fields, not puzzle.series_entries and not puzzle.collection_entries))
    choices = {
        field: [{"id": key, "label": label} for key, label in sorted(values.items(), key=lambda item: (item[1].casefold(), item[0]))]
        for field, values in options.items()
    }
    return candidates, choices


def rules_for(db, user_id):
    return db.scalars(select(OfflineDownloadRule).where(OfflineDownloadRule.user_id == user_id)
                      .order_by(OfflineDownloadRule.id)).all()


def pins_for(db, user_id):
    return set(db.scalars(select(OfflineDownloadPin.puzzle_id).where(OfflineDownloadPin.user_id == user_id)))


def puzzle_summary(puzzle):
    return {"id": puzzle.id, "title": puzzle.title, "type": puzzle.puzzle_type}


@router.get("")
def settings(request: Request, response: Response, db=Depends(get_db)):
    user = principal(request, response, db)
    items = rules_for(db, user.id)
    return {
        "enabled": user.offline_auto_download, "rules": [{"id": row.id, **row.settings} for row in items],
        "pins": sorted(pins_for(db, user.id)), "user_scope": str(user.id),
        "csrf": None if core().api_token_from_request(request) else core().native_auth.csrf_token(request),
    }


@router.put("/enabled")
def set_enabled(payload: Enabled, request: Request, response: Response, db=Depends(get_db)):
    user = principal(request, response, db, write=True)
    user.offline_auto_download = payload.enabled
    db.commit()
    return payload


@router.put("/rules/{rule_id}")
def upsert_rule(rule_id: UUID, payload: Rule, request: Request, response: Response, db=Depends(get_db)):
    user = principal(request, response, db, write=True)
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    key = (user.id, str(rule_id))
    row = db.get(OfflineDownloadRule, key)
    if row is None:
        count = db.scalar(select(func.count()).select_from(OfflineDownloadRule).where(OfflineDownloadRule.user_id == user.id))
        if count >= MAX_RULES:
            raise HTTPException(409, f"Save up to {MAX_RULES} account rules")
    data = payload.model_dump(mode="json")
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    db.execute(insert(OfflineDownloadRule).values(user_id=user.id, id=str(rule_id), settings=data)
               .on_conflict_do_update(index_elements=["user_id", "id"], set_={"settings": data}))
    db.commit()
    return {"id": str(rule_id), **data}


@router.delete("/rules/{rule_id}")
def delete_rule(rule_id: UUID, request: Request, response: Response, db=Depends(get_db)):
    user = principal(request, response, db, write=True)
    db.execute(delete(OfflineDownloadRule).where(
        OfflineDownloadRule.user_id == user.id, OfflineDownloadRule.id == str(rule_id)))
    db.commit()
    return {"deleted": True}


@router.put("/pins")
def update_pins(payload: Pins, request: Request, response: Response, db=Depends(get_db)):
    user = principal(request, response, db, write=True)
    if payload.marked and payload.puzzle_ids:
        from app.permissions import can_discover
        puzzles = db.scalars(select(Puzzle).where(Puzzle.id.in_(payload.puzzle_ids))).all()
        if len(puzzles) != len(payload.puzzle_ids) or not all(can_discover(user, puzzle, play=True) for puzzle in puzzles):
            raise HTTPException(404, "One or more puzzles are unavailable")
        if not all(offline_eligible(db, puzzle, user) for puzzle in puzzles):
            raise HTTPException(409, "One or more puzzles cannot be downloaded")
        insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        db.execute(insert(OfflineDownloadPin).values([
            {"user_id": user.id, "puzzle_id": puzzle.id} for puzzle in puzzles
        ]).on_conflict_do_nothing())
    elif not payload.marked and payload.puzzle_ids:
        db.execute(delete(OfflineDownloadPin).where(
            OfflineDownloadPin.user_id == user.id, OfflineDownloadPin.puzzle_id.in_(payload.puzzle_ids)))
    db.commit()
    return {"pins": sorted(pins_for(db, user.id))}


@router.post("/preview")
def preview(payload: Rule, request: Request, response: Response, db=Depends(get_db)):
    user = principal(request, response, db)
    candidates, _ = catalog(db, user)
    matching = [puzzle_summary(puzzle) for puzzle, fields, standalone in candidates if payload.matches(fields, standalone)]
    return {"count": len(matching), "puzzles": matching[:12]}


@router.post("/selection")
def selection(payload: Selection, request: Request, response: Response, db=Depends(get_db)):
    user = principal(request, response, db)
    rules = [(f"account:{row.id}", Rule.model_validate(row.settings)) for row in rules_for(db, user.id)]
    rules.extend((f"device:{row.id}", row) for row in payload.rules)
    pins = pins_for(db, user.id) | payload.pins
    active = user.offline_auto_download and any(rule.enabled for _, rule in rules)
    if not pins and not active and not (payload.preview_counts and rules):
        return {"user_scope": str(user.id), "matches": [], "counts": {}, "total": 0}
    candidates, _ = catalog(db, user, puzzle_ids=None if active or payload.preview_counts else pins)
    applicable_rules = [
        (key, rule) for key, rule in rules if payload.preview_counts or (active and rule.enabled)
    ]
    counts = defaultdict(int, {key: 0 for key, _ in applicable_rules})
    marked, automatic = [], []
    for puzzle, fields, standalone in candidates:
        matched = []
        for key, rule in applicable_rules:
            if rule.matches(fields, standalone):
                counts[key] += 1
                if active and rule.enabled:
                    matched.append(key)
        if puzzle.id in payload.exclude:
            continue
        if puzzle.id in pins:
            marked.append((puzzle, matched))
        elif matched:
            automatic.append((puzzle, matched))
    results = marked + automatic
    version = core().offline_puzzle_version
    return {
        "user_scope": str(user.id), "total": len(results), "counts": counts,
        "matches": [puzzle_summary(puzzle) | {"version": version(puzzle), "rules": rules}
                    for puzzle, rules in results[:payload.limit]],
    }


@router.get("/choices")
def choices(request: Request, response: Response, db=Depends(get_db)):
    user = principal(request, response, db)
    _, options = catalog(db, user)
    return options
