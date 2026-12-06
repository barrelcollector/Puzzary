"""Bounded Group Solve activity and validated answer-patch reversals."""

import re
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy import delete, select

from app.group_teams import progress_state
from app.models import GroupAction

HISTORY_LIMIT = 100
CORRECTIONS = {"undo", "redo"}
LABELS = {
    "patch": "Edited the puzzle",
    "check": "Checked the puzzle",
    "check_entry": "Checked an entry",
    "hint": "Used a hint",
    "clue": "Opened another clue",
    "reveal": "Revealed the solution",
    "reveal_entry": "Revealed an entry",
    "reveal_cell": "Opened a cell",
    "flag": "Changed a flag",
    "reset": "Reset shared progress",
    "moderation": "Changed session settings or participants",
    "undo": "Undid an edit",
    "redo": "Redid an edit",
}


def actions_for_visit(db, group):
    return list(db.scalars(
        select(GroupAction).where(GroupAction.group_id == group.id,
                                  GroupAction.revision > group.puzzle_started_revision,
                                  GroupAction.revision <= group.revision)
        .order_by(GroupAction.revision.desc()).limit(HISTORY_LIMIT)
    ))


def trim_history(db, group_id):
    db.flush()
    cutoff = select(GroupAction.revision).where(GroupAction.group_id == group_id).order_by(
        GroupAction.revision.desc()
    ).offset(HISTORY_LIMIT - 1).limit(1).scalar_subquery()
    db.execute(delete(GroupAction).where(GroupAction.group_id == group_id, GroupAction.revision < cutoff))


def action_actor(action):
    if action.user_id is not None:
        return action.user_id
    return -action.guest_member_id if action.guest_member_id is not None else None


def _derived_fields(plugin):
    if plugin.collaboration_undo_fields is not None:
        return plugin.collaboration_undo_fields
    return getattr(plugin.collaboration, "group_undo_fields", None)


def _non_patch_state(state, allowed):
    return {key: value for key, value in state.items() if key not in {"_attribution", "answers", *allowed}}


def reversible_patch(plugin, before, after, changed, requested, contributions):
    allowed = _derived_fields(plugin)
    return bool(
        allowed is not None and changed and changed.keys() <= requested.keys()
        and all(event["type"] == "answer" and event["key"] in changed for event in contributions)
        and _non_patch_state(before, allowed) == _non_patch_state(after, allowed)
    )


def inverse_patch(before, keys):
    answers = before.get("answers", {})
    owners = before.get("_attribution", {}).get("owners", {})
    return {
        "answers": {key: answers.get(key, "") for key in keys},
        "owners": {key: deepcopy(owners.get(key)) for key in keys},
    }


def correction_reason(group, plugin, action, actions, user_id, *, can_override, read_only):
    if read_only:
        return "Shared progress is read-only."
    if _derived_fields(plugin) is None or not action.undo_data:
        return "This action cannot be reversed."
    if any(other.reverts_revision == action.revision for other in actions):
        return "This action has already been reversed."
    if action_actor(action) != user_id and not can_override:
        return "Only the player who made this move can change it."
    if any(
        other.revision > action.revision and other.kind != "moderation" and not other.undo_data
        for other in actions
    ):
        return "A later action changed the puzzle in a way that may depend on this move."
    if any(group.cell_versions.get(key) != action.revision for key in action.undo_data["answers"]):
        return "A later move changed part of this edit."
    return ""


def apply_inverse(plugin, before, action, context, solution):
    inverse = action.undo_data["answers"]
    try:
        result = plugin.collaboration(
            deepcopy(before), {**context, "kind": "patch", "changes": inverse, "target": ""}, solution,
        )
    except ValueError:
        raise HTTPException(409, "The puzzle rules no longer allow this edit to be reversed.") from None

    expected = dict(before.get("answers", {}))
    for key, value in inverse.items():
        if value:
            expected[key] = value
        else:
            expected.pop(key, None)
    if (result.get("answers", {}) != expected
            or _non_patch_state(result, _derived_fields(plugin)) != _non_patch_state(before, _derived_fields(plugin))):
        raise HTTPException(409, "Reversing this edit would change other shared progress.")
    return result


def restore_owners(state, action):
    attribution = state.setdefault("_attribution", {})
    owners = attribution.setdefault("owners", {})
    for key, owner in action.undo_data["owners"].items():
        if owner is None:
            owners.pop(key, None)
        else:
            owners[key] = deepcopy(owner)


def completion_change(plugin, before, after, context, solution):
    def complete(state):
        found, total = plugin.progress_counter(progress_state(state, context), solution)
        return total > 0 and found >= total

    was_complete, is_complete = complete(before), complete(after)
    if is_complete != was_complete:
        return "completed" if is_complete else "reopened"
    return None


def public_target(action):
    target = action.target or ""
    if action.kind in {"check_entry", "reveal_entry", "clue"} and re.fullmatch(
        r"[0-9]{1,3}:(across|down)", target,
    ):
        return target
    return ""


def activity_label(action):
    label = LABELS.get(action.kind, "Played the puzzle")
    if action.kind == "moderation":
        if action.target == "teams":
            return "Updated teams"
        if action.target == "session":
            return "Updated session settings"
        return "Moderated participants"
    if action.kind in {"patch", *CORRECTIONS}:
        keys = list(action.changes or {})
        if len(keys) == 1 and re.fullmatch(r"[0-9]{1,3},[0-9]{1,3}", keys[0]):
            column, row = map(int, keys[0].split(","))
            return f"{label} at row {row + 1}, column {column + 1}"
        if keys:
            return f"{label} ({len(keys)} changes)"
        if action.contributions:
            count = len(action.contributions)
            return f"{label} ({count} contribution{'s' if count != 1 else ''})"
    target = public_target(action)
    if target:
        number, direction = target.split(":")
        return f"{label} at {number} {direction}"
    return label


def activity_feed(group, plugin, actions, user, names, styles, *, can_override, read_only, format_time):
    result = []
    for action in actions:
        actor = action_actor(action)
        result.append({
            "revision": action.revision,
            "user_id": actor,
            "name": names.get(actor) or "Former participant",
            "color": styles.get(actor, {}).get("color"),
            "marker": styles.get(actor, {}).get("marker"),
            "at": format_time(action.created_at).isoformat(),
            "kind": action.kind,
            "label": activity_label(action),
            "reverts_revision": action.reverts_revision,
            "completion_change": action.completion_change,
            "correction": "redo" if action.kind == "undo" else "undo",
            "unavailable": correction_reason(
                group, plugin, action, actions, user.id, can_override=can_override, read_only=read_only,
            ),
        })
    return result
