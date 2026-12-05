# Puzzle collections

Open **Collections** from the Puzzle & Game Library. Discover public collections by name, description, or tag. Open a collection to see its puzzle previews and your own progress. **Start playing** opens the first available puzzle. **Continue** opens an in-progress puzzle first, or the next unplayed one. You can also pick any available puzzle from the collection.

## Create and share a collection

Accounts with puzzle metadata permissions can create collections. Choose **New collection**, give it a name, and save. The editor has controls for the description, tags, cover, and viewer access. Search for a puzzle and add it from the results. Use **Move up**, **Move down**, and **Remove** to curate the list. A puzzle can be in more than one collection.

- **Public** collections appear in discovery for signed-in accounts with library access.
- **Unlisted** collections open by link for signed-in accounts with library access.
- **Restricted** collections open for the owner, accounts listed in **Restricted viewers**, and users with permission to manage any puzzle's metadata.

Share the collection's page URL. Players added as restricted viewers can also find the collection under **Shared with me**. Signed-in players can bookmark eligible collections and find them under **Bookmarked**. Bookmarking never grants access. Revoking a viewer's access or changing visibility takes effect when the page is next requested.

Collections can mix puzzles from any installed module. Unlisted, password-protected, draft, scheduled, archived, and unavailable-module puzzles are omitted from the player view. If an existing entry later becomes unavailable, the editor lets the curator move or remove it without displaying puzzle details. Deleting a puzzle removes its memberships. Deleting a collection preserves its puzzles.

Collection order is a suggestion. If a puzzle also belongs to a sequential series, its existing prerequisites still apply.

## API

Use a Puzzary API token in the `Authorization: Bearer <token>` header. The token's account needs `api.use` and `library.view`. Mutations additionally require own or any puzzle metadata permission as appropriate, except for personal bookmarks. Browse these endpoints under **Collections** in the running server's OpenAPI docs.

| Method and path | Purpose |
| --- | --- |
| `GET /api/collections` | Browse public, directly shared, bookmarked, or managed collections. Pass `scope=discover`, `scope=shared`, `scope=bookmarked`, or `scope=managed`. Optional filters are `q` and the tag slug `tag`. Pass the returned `next_offset` to get the next page. |
| `POST /api/collections` | Create a collection owned by the token's account. |
| `GET /api/collections/{id}` | Read metadata, eligible entries, safe previews, personal progress, and the suggested next puzzle. |
| `GET /api/collections/{id}/edit` | Read edit settings, entry IDs, and eligible puzzles to add. Accepts `q` and `offset` for candidate search. |
| `PUT /api/collections/{id}` | Replace settings. |
| `DELETE /api/collections/{id}` | Delete the collection. |
| `POST /api/collections/{id}/entries` | Add a puzzle using `{"puzzle_id":"…"}`. |
| `PATCH /api/collections/{id}/entries/{entry_id}` | Move or remove an entry. Send `{"action":"up"}`, `{"action":"down"}`, or `{"action":"remove"}`. |
| `PUT /api/collections/{id}/cover` | Upload a PNG, JPEG, or WebP using the multipart field `image`. |
| `DELETE /api/collections/{id}/cover` | Remove the cover. |
| `PUT /api/collections/{id}/bookmark` | Bookmark the collection for the token's account. |
| `DELETE /api/collections/{id}/bookmark` | Remove the account's bookmark. |

For create and replace, send JSON with `title`, optional `description`, `visibility` (`public`, `unlisted`, or the default `restricted`), `tag_ids` containing existing tag IDs, and `viewers` containing account names for restricted access. Omitted optional fields use their defaults on replace. Fetch covers from the returned `cover_url` with the same token. A collection can hold up to 100 puzzles.
