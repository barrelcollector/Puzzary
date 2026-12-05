# Group Solve

Group Solve lets several people work on the same supported puzzle. A puzzle
module must explicitly provide collaboration behavior; modules without it stay
available for solo play only.

## Host a session

From a supported puzzle, expand **Group Solve** and create a session. Depending
on the host's permissions, a session can use invite-only access, approval,
participant limits, optional guests, a guest password, or listing in the public
lobby. A public listing exposes only the information needed to choose a session,
not its code, password, hidden puzzle data, or shared answers.

Hosts can approve participants, kick someone while allowing a later rejoin,
block someone from rejoining that session, assign player or read-only spectator
roles, lock new joins, pause shared edits, change session settings, transfer
host control to an eligible player account, or close the session. Moderation is
enforced by the server and recorded as solution-free session events. Guests are
scoped to their one session and never receive account, library, or
administration access.

## Join and collaborate

Join from **Group Solve**, an invite link, or a public lobby card. The shared
state is authoritative on the server. Participant focus, pointers, and recent
contributions may be shown when the module supports them, but presence data is
kept separate from saved answers.

Conflicting edits to the same part of a puzzle are rejected instead of silently
overwriting newer work. Reconnecting restores the current shared state. Group
progress is separate from each participant's personal puzzle progress,
attempts, and uploaded work.

## Watch as a spectator

Use **Join as spectator** on a lobby card or select it when joining by code or
as a guest. The existing invitation, account, password, and approval rules
still apply. The session lists spectators separately and counts them against a
separate 50-spectator limit. Hosts can approve or remove spectators, promote a
spectator when there is room for another player, and turn **Allow spectators**
off. Turning it off removes active spectators and cancels their pending joins.
Existing sessions allow spectators until a host turns the setting off.

Spectators see the current shared board and progress when joining or
reconnecting. They cannot send gameplay edits or player pointers, and they
do not take a player slot, receive an assignment, or earn credit for watching.
Existing contributions remain attributed if someone changes roles. Only
active, eligible players can take over as host.

Collaboration modules with the standard adapter display committed shared state.
The shipped Takuzu and Jigsaw modules are covered by the spectator regression.
Jigsaw shows other players' committed placements. Piece motion during a drag
requires support from the Jigsaw module.

## Privacy and availability

Draft, archived, hidden, and otherwise private puzzles are never made public by
the lobby. Password and permission checks still apply when a session is joined
through a direct link. Group Solve requires a connection and is not included in
offline puzzle downloads.

For module developers, the collaboration hooks and validation requirements are
documented in the [puzzle module contract](puzzle-modules.md). API clients should
use the live OpenAPI reference at `/docs` so their requests match the deployed
core version and installed modules.
