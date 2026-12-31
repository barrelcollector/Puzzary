# Demo Mode

Demo Mode lets signed-out visitors try selected puzzles without registering or
using single sign-on. It starts disabled.

## Enable the demo

Open **Admin → Settings → Demo Mode**. Enable the demo and select up to 40
public, published puzzles from compatible installed modules. Search by title or
puzzle ID. The first-run wizard also offers the enable switch on its **Puzzle
modules and content** step. Configure the selection and limits in Demo Mode
settings.

The demo uses the selected puzzles from the installed modules. Start with a
few representative examples from your library. Drafts, scheduled or archived
puzzles, unlisted or password-protected puzzles, and puzzles in a series are
excluded. A puzzle disappears from the demo when its module is disabled or
its publication or access settings make it ineligible.

## Play, reset and exit

Open **Try Demo** on the login page. The demo library shows only the puzzles
selected for the demo. Progress and completion apply to the current browser
session. **Reset Demo** clears progress while retaining the original expiry
time and move budget. **Exit Demo** ends the session and clears its progress.

The optional account prompt lets visitors exit and go to sign-in or
self-registration. Registration appears only when the server offers it.
Account progress starts separately from the demo.

## Limits and privacy

Administrators can configure session lifetime, maximum simultaneous sessions,
IP-based starts per minute and moves per session. Demo play has a short burst
limit and a storage cap. The default lifetime is 45 minutes. Disabling the
demo revokes all sessions immediately. Expired sessions and admission counters
are removed automatically, including after an application restart.

The demo uses a dedicated session record and dedicated play routes. Demo
activity is excluded from account progress, permanent solves, rewards,
leaderboards, notifications, and Puzzary's application backups. Group Solve,
printing, uploads, and administration remain account features.

## Module compatibility

Core includes compatibility for installed Maze, Minesweeper, Sudoku, Takuzu,
and Word Search modules. Additional installed modules can set
`PuzzleType.supports_demo = True` when their web play template and script work
through the common `data-progress-url` and solo action adapter. Demo Mode
uses the module's existing progress normalizer and, where provided,
collaboration rules for checks and moves. Extra module-specific APIs and
solution reveal are outside the demo contract.
