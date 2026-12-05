# Public sharing previews

Share a public puzzle’s ordinary link or use **Share preview** on the puzzle
page. Both links offer its title, type, and a thumbnail to messaging apps.
For an unlisted puzzle, turn on **Public sharing preview** in **Admin → Puzzles**
and share its link. A thumbnail uploaded in **Edit Puzzle** is used on the
library card and share preview when artwork is permitted. Other cards use
the available puzzle artwork or a board diagram. **Open puzzle** continues
to the normal sign-in and play flow.

In **Admin → Series**, edit a series, enable the same setting, and follow
**Open public preview** after saving. The title and description become public.
The page lists only stages with their own public previews. Stages locked behind
prior completion stay hidden.

Previews are automatic for eligible public puzzles. Unlisted puzzles and
series require the preview setting. Removing that opt-in revokes the preview
for those items. Private, unpublished, password-protected, archived, and
sequentially locked puzzles remain protected. Preview cards exclude player
progress, solutions, and hidden artwork. Guest access links retain their
existing controls and use generic social metadata.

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
