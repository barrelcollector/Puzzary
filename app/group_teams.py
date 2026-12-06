"""Cooperative teams local to a Group Solve session."""
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field, StringConstraints

MAX_TEAMS = 12
TeamId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{16}$")]
TeamColor = Annotated[str, StringConstraints(pattern=r"^#[A-Fa-f0-9]{6}$")]


class TeamSettings(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    capacity: int | None = Field(default=None, ge=1, le=50)
    color: TeamColor | None = None


class CreateTeam(TeamSettings):
    action: Literal["create"]


class UpdateTeam(TeamSettings):
    action: Literal["update"]
    team_id: TeamId


class RemoveTeam(BaseModel):
    action: Literal["remove"]
    team_id: TeamId


class AssignTeam(BaseModel):
    action: Literal["assign"]
    participant_id: int
    team_id: TeamId | None


class BalanceTeams(BaseModel):
    action: Literal["balance"]


TeamChange = Annotated[CreateTeam | UpdateTeam | RemoveTeam | AssignTeam | BalanceTeams,
                       Field(discriminator="action")]


def membership(teams):
    return {participant: team["id"] for team in teams for participant in team["participant_ids"]}


def context(teams, participants):
    eligible = set(participants)
    active = [{**team, "participant_ids": [player for player in team["participant_ids"] if player in eligible]}
              for team in teams]
    return {"participants": participants, "teams": active, "team_by_participant": membership(active)}


def remove_participant(teams, participant):
    return [{**team, "participant_ids": [player for player in team["participant_ids"] if player != participant]}
            for team in teams]


def apply_change(teams, participants, change):
    by_id = {team["id"]: team for team in teams}
    target = getattr(change, "team_id", None)
    if target is not None and target not in by_id:
        raise HTTPException(404, "Team not found in this session")
    if change.action in {"create", "update"}:
        if any(team["id"] != target and team["name"].casefold() == change.name.casefold() for team in teams):
            raise HTTPException(409, "A team already uses this name")
        settings = {"name": change.name, "capacity": change.capacity, "color": change.color}
        if change.action == "create":
            if len(teams) >= MAX_TEAMS:
                raise HTTPException(409, f"A session can have up to {MAX_TEAMS} teams")
            return [*teams, {"id": uuid4().hex[:16], **settings, "participant_ids": []}]
        if change.capacity is not None and len(by_id[target]["participant_ids"]) > change.capacity:
            raise HTTPException(409, "Move players out of this team before lowering its capacity")
        return [team | settings if team["id"] == target else team for team in teams]
    if change.action == "remove":
        return [team for team in teams if team["id"] != target]
    if change.action == "assign":
        if change.participant_id not in participants:
            raise HTTPException(404, "Active player not found in this session")
        if membership(teams).get(change.participant_id) == target:
            return teams
        updated = remove_participant(teams, change.participant_id)
        if target is not None:
            destination = next(team for team in updated if team["id"] == target)
            if destination["capacity"] is not None and len(destination["participant_ids"]) >= destination["capacity"]:
                raise HTTPException(409, "This team is full")
            destination["participant_ids"].append(change.participant_id)
        return updated
    if len(teams) < 2:
        raise HTTPException(409, "Create at least two teams before distributing players")
    balanced = [{**team, "participant_ids": []} for team in teams]
    for player in participants:
        available = [team for team in balanced if team["capacity"] is None
                     or len(team["participant_ids"]) < team["capacity"]]
        if not available:
            break
        min(available, key=lambda team: len(team["participant_ids"]))["participant_ids"].append(player)
    return balanced


def progress_state(state, team_context):
    return {**state, **{f"_{key}": value for key, value in team_context.items()}}
