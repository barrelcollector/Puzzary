# Public sharing previews

In **Admin → Puzzles**, turn on **Public sharing preview** and save. Open the
puzzle and follow **Share preview**, then copy that page’s address. The preview
shares the puzzle’s title, type, and a thumbnail. **Open puzzle** follows the
ordinary play link, where existing sign-in and play permissions apply.

In **Admin → Series**, edit a series, enable the same setting, and follow
**Open public preview** after saving. The title and description become public.
The page lists only stages with their own public previews. Stages locked behind
prior completion stay hidden.

Previews start off for all puzzles and series, including imported puzzles.
Unlisted, unpublished, password-protected, and archived puzzles cannot have
active previews. Turning the setting off makes the preview and every version
of its image unavailable from Puzzary. Guest access links retain their existing
controls and use generic social metadata.

Set **Public base URL** in the instance settings to the externally reachable
HTTPS origin. Puzzary uses that origin plus any configured ASGI root path for
canonical and image URLs. Allow anonymous access to the share page and image
through the reverse proxy. External crawlers generally cannot reach LAN-only
servers or servers behind a proxy sign-in screen. Messaging platforms manage
their own caches and may retain previously fetched previews, including after
you disable sharing. Puzzary changes the image URL when preview content changes.

Administrators can also set sharing with a JSON body of `{"enabled": true}`
using `PUT /api/puzzles/{id}/share-preview` or `PUT /api/series/{id}/share-preview`.
The response includes the URL when the item can be shared.
