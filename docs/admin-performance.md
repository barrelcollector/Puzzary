# Admin performance

The dashboard loaded every dictionary word and its related objects to compute
summary counts. Counting definitions without clues then fetched the deferred
properties of each definition in a separate query. Server-rendered pages also
opened a second database connection for appearance settings while the first
connection stayed checked out. Concurrent requests amplified both costs.

The dashboard now aggregates counts in SQL and streams only the legacy clue
properties needed for the exact clue count. It loads the latest eight words
and their definitions in a batch. The clue scan still grows with the number of
active definitions without a clue tag, with a bounded working set. Theme and
instance settings reuse the request's original database session.

Puzzle and dictionary list filters still apply across the full matching
library in both layouts. Tag relationships and word-bank details show up to
50 rows per page. Series and publishing editors search puzzle options on the
server and retrieve up to 30 at a time. Saving still checks the user's
permissions and the selected puzzle on the server. The migration adds
indexes for newest-first puzzle lists and reverse tag lookups.

Hidden Group Solve tabs skip pointer polling and check the fallback snapshot
every ten seconds. The WebSocket still carries real-time changes, and a tab
requests a fresh snapshot when it returns to the foreground. The service
worker combines simultaneous requests to synchronize queued offline progress.

## Local benchmark

Measured over loopback on a Windows PC with a Core i7-8700K, 32 GB RAM, one
Uvicorn process, and SQLite. The small and large fixtures started with 300
and 6,000 generated words and 74 and 1,214 generated puzzles, respectively.
Startup loaded the test installation's default content. The later large
fixture included two extra word banks for pagination coverage. The baseline
was commit `3185f5b`.

| Request | Before median / p95 | After median / p95 |
| --- | ---: | ---: |
| Small dashboard, new layout | 183 / 430 ms | 32 / 307 ms |
| Small dashboard, old layout | 184 / 245 ms | 43 / 46 ms |
| Large dashboard, new layout | 2,963 / 3,223 ms | 73 / 437 ms |
| Large dashboard, old layout | 2,973 / 2,990 ms | 77 / 163 ms |
| Large publishing editor, new layout | 102 / 182 ms | 31 / 36 ms |
| Large metadata save, new layout | 12 / 34 ms | 11 / 15 ms |

The serial samples include the first request and template warm-up. Dashboard
statements fell from about 5,232 to 25 on the large fixture. One page request
held one database connection, down from two. The new publishing editor
response decreased from 207 KB to 13 KB on the large fixture.

| Concurrent large dashboard requests, same session | Before median | After median |
| --- | ---: | ---: |
| 1 | 3.01 s | 73 ms |
| 2 | 5.55 s | 104 ms |
| 5 | 15.01 s | 559 ms |
| 10 | 33.05 s | 1.20 s |

Headless Chromium navigated to alternating admin and library pages across
1, 2, 5, and 10 tabs in one browser context. At ten tabs, the median fell
from 2.64 s to 797 ms and the slowest fell from 16.78 s to 1.28 s. A
separate-session two-tab control also slowed down on the baseline, consistent
with shared server work. Chromium reported these tabs as visible. A separate
visibility simulation checked that Group Solve stops pointer requests while
hidden and refreshes its snapshot on return.

Initial targets are p95 under 2 seconds for a usable admin page and p95 under
1 second for routine actions on a representative LAN install. CI enforces
query, loaded-row, page-size, connection, and browser reconciliation limits.
Production network timings, PostgreSQL lock waits under live load, and native
desktop background-tab behavior remain unmeasured.

Run this benchmark from the repository root with the application
dependencies, official plugins, and Chromium installed.

```sh
PYTHONPATH=. python scripts/verify_admin_performance.py --words 6000 --browser
```
