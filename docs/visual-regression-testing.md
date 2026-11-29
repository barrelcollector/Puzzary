# Responsive visual regression testing

Puzzary has one configurable browser-rendering matrix for layout and visual
regression checks. It uses deterministic application data, Chromium, a fixed
clock, UTC, reduced motion, a fixed device scale factor and light appearance.
The runner captures the visible viewport, audits the page for horizontal
overflow and clipped controls, records browser errors, and compares approved
desktop and phone screenshots within a bounded pixel tolerance.

## Quick and full runs

The pull-request smoke set covers representative desktop, 4:3, tablet, phone
portrait and phone landscape viewports across login, library, puzzle play,
Group Solve, Offline Mode and puzzle creation. It also opens the collapsed
navigation on narrow screens.

```text
python scripts/run_core_ci.py visual-smoke
```

The scheduled full run expands that set across widescreen, laptop, 4:3,
multiple ultrawide sizes, tablet portrait, phone portrait and phone landscape.
It also covers account, dashboard, series and setup pages, plus 125% text
scaling on a phone viewport.

```text
python scripts/run_core_ci.py visual-full
```

The viewport and route lists live in `scripts/visual_matrix.json`. Add new
critical routes and stable fixture states there rather than creating a second
matrix. `PUZZARY_VISUAL_OUTPUT` selects the artifact directory. Without it,
artifacts are written inside the disposable QA directory.

## Review artifacts and failures

Every run writes:

- `current/`: one PNG for every rendered route and viewport;
- `reports/visual-matrix.json`: dimensions, overflow and clipped-control data,
  comparison ratios, pending device requirements and failures;
- `diffs/`: amplified pixel differences when a baseline changed.

GitHub Actions retains smoke artifacts for 14 days and scheduled full-matrix
artifacts for 30 days. Download the artifact named in the failed job and review
the current image, approved baseline and diff together. A failure must be fixed
or deliberately approved; the workflow never accepts new screenshots itself.

## Approve an intentional visual change

Run the smoke suite first, inspect every changed PNG, and only then update the
approved images:

```text
python scripts/run_core_ci.py visual-smoke --update-visual-baselines
git diff -- tests/visual-baselines
python scripts/run_core_ci.py visual-smoke
```

Approved images are stored by runner operating system under
`tests/visual-baselines/<platform>`. Linux references are used by GitHub
Actions and Windows references support local development without weakening the
pixel threshold for platform-specific font rasterization. Do not update them
only to make a failing job green. Confirm that text remains readable, actions
are reachable, navigation works, and the intended layout change is consistent
on desktop and phone.

## Device naming

The requested “iPhone Duo” remains explicit in the configuration as a pending
device because no confirmed Apple model or CSS viewport is known by that name.
Once the intended model is identified, add its verified CSS viewport and
relevant folded/unfolded modes. Do not substitute hardware pixel resolution or
guess another foldable device profile.
