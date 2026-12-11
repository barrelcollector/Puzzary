# API clients and print automation

Puzzary exposes one authenticated API for external applications, print services,
and automation clients. Core owns the API contract and puzzle data; clients own
their presentation, configuration, polling, actions, and lifecycle. Examples
below use the reserved documentation host `https://puzzary.example.test` and
placeholder identifiers. Replace them at deployment time; never commit an API
token or a real private hostname.

## Authentication and permissions

Create a dedicated Puzzary account for each automation client and issue its API token from **Admin > Users > Security**. Send the token as a bearer credential:

```text
Authorization: Bearer YOUR_ACCOUNT_API_TOKEN
```

Bearer requests also require the account's `api.use` capability. Reading print manifests requires `library.view` and `puzzles.print`; triggering generation additionally requires `puzzles.generate` and the applicable create/publish permissions. Keep generation and read-only printing on separate accounts when they do not need the same authority.

## Automation workflow

Discover the generation contract before constructing a request:

```bash
curl --fail --silent \
  -H "Authorization: Bearer $PUZZARY_API_TOKEN" \
  https://puzzary.example.test/api/puzzle-types
```

Generate a reproducible puzzle:

```bash
curl --fail --silent \
  -X POST \
  -H "Authorization: Bearer $PUZZARY_API_TOKEN" \
  -H "Content-Type: application/json" \
  --data '{"puzzle_type":"your_installed_module","difficulty":"easy","seed":"automation-example"}' \
  https://puzzary.example.test/api/puzzles/generate
```

The response includes the new puzzle ID, safe play and print payloads, publication state, and canonical URL. Puzzle generation never returns the solution payload.

Request one spoiler-free print manifest for selected puzzles and a published issue bundle:

```bash
curl --fail --silent \
  -X POST \
  -H "Authorization: Bearer $PUZZARY_API_TOKEN" \
  -H "Content-Type: application/json" \
  --data '{"puzzle_ids":["PUZZLE_ID_1","PUZZLE_ID_2"],"issue_ids":["ISSUE_ID"]}' \
  https://puzzary.example.test/api/print/manifest
```

Or resolve the latest available printable puzzle and latest published issue:

```json
{
  "latest_puzzle": true,
  "latest_issue": true
}
```

The manifest has schema `puzzary.print-manifest.v1`. Each puzzle job contains its `print_payload`, layout metadata, canonical page, browser-print URL, short-lived authenticated render URL, API PDF URL, and API PNG URL. Each issue job contains its immutable ordered module snapshot and combined PDF URL. Duplicate selectors are collapsed while preserving requested order. Draft issues are rejected because they do not have immutable bundle snapshots.

Fetch `pdf_url` with the same bearer header. A `render_url` carries a puzzle-specific token that expires after 15 minutes and should be treated as sensitive; request a new manifest instead of storing it. Print feeding, cutter commands, queues, retries, and physical-printer status remain the print service's responsibility.

## Revision-aware play and authoring

Puzzle summary and progress responses include `puzzle_revision` and
`play_version`. Send the play version loaded with the board as the
`X-Puzzary-Play-Version` header on action, attempt, progress, activity, and reset
requests. Include the board’s revision in `X-Puzzary-Puzzle-Revision` to preserve
its exact version across compatible edits. If the server returns HTTP 409, reload the board
and its progress before sending more edits. Existing callers can omit the
header while the puzzle is still on play version 1.

Accounts with edit permission for a puzzle can list history at
`GET /api/admin/puzzles/{id}/revisions` and compare at
`GET /api/admin/puzzles/{id}/revisions/{number}?compare={other_number}`.
Use the response's `next_before` as the `before` query parameter to page back.
To restore, send `POST /api/admin/puzzles/{id}/revisions/{number}/restore` with
`expected_head` set to the current revision and an optional `change_note`.
A changed head returns HTTP 409. Manual edit requests can include an optional
`X-Puzzary-Change-Note` header.

## Client responsibilities

External clients should discover supported puzzle types through
`GET /api/puzzle-types`, retrieve data only through authenticated API routes,
and enforce no independent copy of Puzzary permissions or publication rules.
Use separate least-privilege accounts for read-only display, generation, and
administration when those responsibilities differ. Clients must keep bearer
tokens out of URLs, user-visible state, notifications, analytics, and logs.

Puzzary does not install, configure, update, restart, or remove external client
software. Client-specific entities, media browsers, dashboards, actions,
services, and release processes belong to their respective projects.

## Existing issue and print endpoints

- `GET /api/account/stats` returns statistics scoped to the authenticated account.
- `GET /api/puzzle-types` returns the currently available module contracts.
- `GET /api/puzzles` returns permission-filtered puzzle metadata and supports
  availability, completion status, printable-only, and puzzle-type filters.
- `GET /api/puzzles/latest?printable=true` returns the newest accessible printable puzzle.
- `GET /api/puzzles/{id}` returns one puzzle's safe print payload.
- `GET /api/puzzles/{id}/print-preview` returns layout and print/render/PDF/PNG URLs.
- `GET /api/puzzles/{id}/print.pdf` downloads one rendered PDF.
- `GET /api/puzzles/{id}/print.png` downloads the spoiler-free print sheet as an image.
- `GET /api/issues/latest` returns the latest published issue and ordered module payloads.
- `GET /api/issues/{id}` returns a selected issue.
- `GET /api/issues/{id}/print.pdf` downloads the combined issue PDF.
- `POST /api/issues`, `PUT /api/issues/{id}`, and `POST /api/issues/{id}/publish` create and publish bundles for authorized automation accounts.

All selections are authorized server-side. Draft, archived, scheduled, unlisted, password-protected, and sequential-series content keeps its normal Puzzary access rules.


## Offline download requests

Use a personal API token with API access, library access, and puzzle play
permission. These endpoints act on the authenticated account. They do not
accept another user ID or a device ID. The API records desired downloads.
Each applicable device fetches its copies when Puzzary is open and online.

| Endpoint | Request and result |
| --- | --- |
| GET /api/offline/downloads | Returns the master switch, all saved account rules, and explicit puzzle IDs. |
| PUT /api/offline/downloads/enabled | Set the master switch with {"enabled": true}. |
| PUT /api/offline/downloads/rules/{rule_id} | Create or replace a named rule using a stable client-generated UUID. |
| DELETE /api/offline/downloads/rules/{rule_id} | Remove a rule. Repeating a deletion is safe. |
| PUT /api/offline/downloads/pins | Send {"puzzle_ids": ["id1", "id2"], "marked": true} to request a batch, or false to unmark it. |
| POST /api/offline/downloads/preview | Send a rule and receive a count and up to 12 eligible matches. |
| GET /api/offline/downloads/choices | Lists choices allowed for the current account, with stable IDs and labels. |

Repeated PUTs with the same identifier and data are idempotent. Lists return
all saved account rules (up to 20) and explicit requests. Pin changes accept
up to 100 unique puzzle IDs per request. Use smaller batches for very large
changes. These endpoints have no separate per-minute quota. The download
planner batches work per device and polls about once per minute while open.
The API does not guarantee a time by which devices finish downloading.

A simple rule has name, enabled, mode set to simple, and a simple object
with any of types, series, collections (arrays of IDs), and standalone
(a boolean). An advanced rule uses mode advanced and an advanced query.
For example:

```json
{
  "name": "Holiday collection",
  "enabled": true,
  "mode": "advanced",
  "advanced": {
    "op": "all",
    "children": [
      {"op": "condition", "field": "collection", "comparison": "is", "values": ["collection-id"]},
      {"op": "condition", "field": "title", "comparison": "contains", "values": ["Holiday"]}
    ]
  }
}
```

Group operators are all, any, and not. NOT takes one child. Conditions
support is, is_not, in, not_in, is_empty, and is_not_empty. Title, difficulty,
and theme also accept contains, does_not_contain, and starts_with. Queries
are limited to 40 nodes and five levels. Types use module slugs; series,
collections, creators, and tags use stable IDs as strings. Rule evaluation
and manual requests both apply the regular offline eligibility checks.

401 indicates missing or invalid authentication. 403 indicates missing
permissions. 404 indicates an unavailable puzzle. 409 indicates a rule limit
or a puzzle that cannot be downloaded. 422 indicates invalid input. The
device's saved copies and progress are separate from account requests.
