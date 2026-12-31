# Publishing and printing

Puzzary uses each installed module's print contract to create spoiler-free
browser layouts, PDF files, and PNG images. The web interface is the primary
place to print individual puzzles and assemble published issues.

## Export a puzzle

Open a puzzle and choose **Export**. If the module offers image downloads,
choose **Print or download PDF** to open the paper preview. From the preview,
choose **Print** or **Download PDF**. The sheet uses the module's instructions
and layout and can include the canonical online link or QR code. Paper exports
use player-safe puzzle content.

Modules that support progress-aware printing offer **Blank puzzle** and
**Current puzzle state** in the preview. Blank remains the default. Current
state uses the signed-in player's saved progress, or the authorized shared
state when opened from Group Solve. Supported play modules flush pending edits
before opening the preview. Modules that have not declared progress-aware
printing clearly remain blank-only.

Paper previews and PDFs require a server connection. Core authorizes and loads
current progress when preparing the sheet.

After completing a Color puzzle, choose **Export → Download artwork (PNG)**.
The image includes your fills, outlines, and selected background at the
artwork's dimensions. This also works when revisiting saved completed artwork,
during an authorized completed Group Solve, or from a downloaded offline copy.
The standalone PNG omits print margins, instructions, and play controls.

## Publish an issue

Under **Admin > Publishing**, create an issue, add printable puzzles and text
sections, arrange them, and preview the combined output. Publishing stores an
immutable ordered snapshot of the print content. Later edits, archival, module
updates, or removal of a source puzzle do not change that published edition.

To revise an issue, duplicate it into a new draft and publish the replacement.
Archiving removes an issue from ordinary availability without deleting its
history.

## Automation

External print services should request authorized print manifests and retrieve
the returned PDF or PNG URLs rather than reconstructing module layouts. Render
URLs are short-lived credentials and should not be stored or logged. Queueing,
printer status, cutter commands, and retry policies remain responsibilities of
the external print service.

See [API clients and print automation](api-clients.md) for authentication,
permissions, manifest selection, and issue endpoints. The deployed server's
`/docs` page is authoritative for the exact request and response schemas.
