# Puzzle training

ChessBeacon's first puzzle activity reuses the vendored `python-chess` rules,
the shared HTTP transports, account service, NVDA speech coordinator, and the
same labeled 64-square control pattern used by board workspaces. Puzzle domain
code lives in `accessible_lichess.puzzles`; the native dialog is an adapter.
Lichess I/O runs on daemon workers and callbacks are fenced by the dialog's
load generation.

## Current implementation

Open **Puzzles** from the main menu. The dialog can load the public daily
puzzle, continue personalized training with the remembered theme/difficulty,
or open a public puzzle ID or
`lichess.org/training/<id>` URL. Personalized training has a theme/angle combo
with the 75 entries in Lichess's published catalogue, grouped by category, plus
a field for another Lichess theme slug. The **Theme info** action speaks the
catalogue description when Lichess publishes one. It also has the five
documented relative difficulty options. Lichess defines difficulty
relative to the signed-in player's puzzle rating, or 1500 when anonymous.
ChessBeacon remembers the last theme and difficulty in NVDA preferences and
keeps the five most recently used themes at the top of the picker. **Continue
training** uses those preferences and is the default focus. **Choose training**
opens its own configuration page; **Open puzzle** has a separate ID/URL page;
offline management, Storm and Racer are under **More options**. Escape from a
page returns to puzzle selection and Escape from selection returns to the main
menu. The board can be explored with labeled square controls. Select a piece
and destination, or focus the unified move/command input with **I** and enter
SAN such as `Nf3` or UCI such as `e2e4`. UCI notation also permits
underpromotion, for example `a7a8n`. Accepted typed moves leave focus in the
input for the next move.

After the first personalized puzzle loads, ChessBeacon requests a batch of up to
three puzzles in a worker. The queue is bounded, removes duplicate IDs, and is
scoped to the signed-in account generation, theme, difficulty, and training
mode. Selecting a prefetched puzzle opens its board immediately; a changed
account or filter discards incompatible queued puzzles. If the queue is empty,
the normal personalized next-puzzle endpoint remains the fallback.

The board appears after a puzzle loads. **Retry** restarts the current puzzle
as local practice, preserves incorrect moves for review, and cannot create a
second rated result. Hint and Show solution are available only while solving;
Review appears after an incorrect move, assistance, reveal or solve. Escape from an active independent
attempt asks before returning to the puzzle source picker; Escape from the
picker returns to the main menu.

The active board also has context actions to open or copy the official puzzle
URL, copy the current position's FEN, and open the original Lichess game when
its game ID is available. With a square focused, **Ctrl+F** speaks the current
FEN like the shared View board.

The puzzle board keeps the View-mode navigation: arrow keys move through
squares in the displayed orientation; **F** flips orientation; **O** reads the
focused square; **L** reads the last move; **C** reports the last capture; **M**
reads legal moves and **Shift+M** legal captures from the focused square; and
**K/Q/R/B/N/P** cycle focus through that piece type (Shift reverses direction).
At puzzle launch, **L** identifies the preceding game move and its actual moving
color from the puzzle's zero-based `initialPly`. When the API omits `lastMove`,
the move is reconstructed from the source game PGN when available.
Press **I** for the unified move and shared View-mode command input. It accepts
`b [square]`, `p [piece]`, `s [rank or file]`, `last`, `status`, `context`,
`readmoves`, deterministic board inspections such as `value`, `threats`,
`mobility`, `compare`, `pieces`, `weakpieces`, `control`, `access`, `files`,
`file`, `rank`, `diagonal`, `whatif`, and `uncontrolled`, plus SAN/UCI move
entry. It uses the shared command history, error presentation, verbosity and
read-only report viewer. Engine and analysis-mode commands are excluded.
Inspection commands read the current puzzle position; move commands submit a
puzzle attempt. With a board square focused, **H** requests a hint, **Shift+H**
reveals the solution, **Ctrl+R** retries as practice, **Ctrl+Enter** requests
the next puzzle, and **Ctrl+I** reads non-solution puzzle information. Tab
moves directly to the move or command input; Shift+Tab moves to Puzzle
selection. Arrow keys navigate among squares; unhandled and modified gestures
pass through to normal wx/NVDA processing.

ChessBeacon checks puzzle solution legality before displaying a puzzle. A
legal incorrect move leaves the position unchanged and is recorded locally;
an illegal move is not recorded. The official reply is played locally after a
correct move. Hint and solution actions mark the current session as practice.
Square-selected promotions offer Queen, Rook, Bishop, and Knight; Escape
cancels without submitting a move. Progressive hints give one known tactical
idea, piece, source square, destination square, then a fully described move.
Unavailable theme hints are skipped, move-specific progression resets after a
correct ply, and further hints direct the user to the separate solution reveal.
Show solution moves the board to the puzzle's initial position and starts a
step-by-step review of the complete line. Page Down advances, Page Up reverses,
Home and End jump to the endpoints, and **L** repeats the move at the displayed
position. The existing `readmoves` command presents the complete described
solution in a read-only viewer.
Independent results from personalized training are sent once through
the documented batch submission endpoint. ChessBeacon reports rating change
only when the response includes Lichess's confirmed `ratingDiff`; a request
failure is treated as an uncertain outcome and is never automatically retried.
Daily and ID-opened puzzles currently remain local practice.
Move feedback uses ChessBeacon's shared wording. Completion speech distinguishes
independent success, completion after a mistake, assisted completion, and
practice success, then reports the solver's move count and known theme labels.
Theme information is withheld until the attempt is complete or the user requests
assistance.

**Replay mistakes** requests the remaining replay IDs for the selected theme
and selected 7, 30, 90, or 365-day period, then loads each puzzle from the public ID endpoint. Moving to the next
item records a local session count (solved independently or needed retry/help);
it does not submit replay outcomes. **History and performance** reads a
30-entry activity page and dashboard for the selected period, then presents
returned totals and the selected theme's attempts, first-try accuracy, and
Lichess-reported performance when available. It also compares themes when
Lichess reports at least five attempts per theme. Choose **Older entries**
to page with Lichess's `before` timestamp cursor while keeping the selected
period as the `since` bound; entries include their local date and time. A user
can open a past puzzle as local practice. **Puzzle Storm
stats** accepts a Lichess username (prefilled
from the signed-in account when available), requests the public 30-day
dashboard on a worker, and speaks only the official high scores and daily
aggregates returned by Lichess.

**Offline practice** uses **Import offline CSV** to register a local,
uncompressed Lichess puzzle database file. Import scans the CSV on a worker and
stores its path in NVDA preferences; it does not copy or download the database.
The official `.csv.zst` export must be decompressed before selection. Offline
practice filters by the selected theme and a user-entered puzzle-rating range,
uses a bounded random sample, validates the puzzle line locally, and never
submits outcomes to Lichess. Local attempts, outcomes, theme totals, and retry
mistakes are stored separately in the per-user ChessBeacon data folder. Use
**Local performance and mistakes** to read those totals and replay the most
recent unsuccessful or assisted attempts. The activity keeps only a bounded
attempt history.

After a puzzle is solved, assisted, or revealed, **Review and analyze** opens a
separate cached Review & Analyze workspace. It contains the original puzzle
position, official solution line, and legal rejected attempts as PGN variations.
The configured local engine and existing review commands are available there
when the shared account-wide fair-play policy authorizes engine use.
**Return to puzzle** restores the same retained attempt, board focus and picker
state. The handoff does not replace the user's separate Review & Analyze
workspace or resubmit a result.

## Verified API capabilities

The current API contract was checked against the [Lichess API specification](https://github.com/lichess-org/api)
and its [puzzle endpoint definitions](https://github.com/lichess-org/api/tree/master/doc/specs/tags/puzzles).
The Storm view follows the published [Puzzle Storm dashboard schema](https://github.com/lichess-org/api/blob/master/doc/specs/schemas/PuzzleStormDashboard.yaml).
Offline CSV fields, CC0 licensing, and the pre-opponent FEN convention follow
the [official Lichess puzzle database documentation](https://database.lichess.org/).

| Capability | Official support | ChessBeacon status |
| --- | --- | --- |
| Daily puzzle | Public `GET /api/puzzle/daily` | Implemented |
| Specific puzzle | Public `GET /api/puzzle/{id}` | Implemented, including training URL parsing |
| Personalized training | `GET /api/puzzle/next` or `GET /api/puzzle/batch/{angle}`; `puzzle:read`; angle/theme, difficulty, color, and batch size (1–50) parameters | Next puzzle plus bounded three-puzzle background prefetch; queue scoped to account generation and filters |
| Result and rating update | `POST /api/puzzle/batch/{angle}` with `puzzle:write`; JSON `solutions` entries include puzzle `id`, `win`, and `rated` | Single outcome implemented for unassisted personalized training; pending/uncertain callbacks are fenced |
| Attempt history | Authenticated `GET /api/puzzle/activity`, NDJSON, `puzzle:read`, `max` and `before` timestamp pagination | Reads 30 recent entries with an Older entries action and opens a selected entry locally |
| Replay mistakes | Authenticated `GET /api/puzzle/replay/{days}/{theme}`, `puzzle:read` | Selectable 7-, 30-, 90-, or 365-day replay queue with local progress summary; replay results are not submitted |
| Puzzle dashboard | Authenticated `GET /api/puzzle/dashboard/{days}`, `puzzle:read` | Shows API attempt totals, first-try accuracy, average rating, and up to three theme-performance labels |
| Puzzle Storm stats | Public `GET /api/storm/dashboard/{username}`, 0–365 history days; `high` and `days` aggregates | Speaks documented high scores and returned 30-day run aggregates |
| Review & Analyze | Existing local PGN review and engine workspace | Post-attempt puzzle PGN handoff in its own cached Review-only workspace; return preserves the active puzzle session |
| Puzzle Racer | `POST /api/racer` requires `racer:write`; it creates a private race. The creator must join the returned race page and manually start it. `GET /api/racer/{id}` reads a race that is retained for 30 minutes | **Create Puzzle Racer** creates the race through the documented API, then opens its official Lichess URL so the user can join/start it. Timed solving and live race participation remain on Lichess. A separate website action opens the general Racer page. |
| Theme catalogue | Lichess training theme catalogue and theme source XML; batch API accepts the angle string | Published catalogue and descriptions bundled; categorized combo, description action, persisted last theme/difficulty, and five recent themes |
| Offline puzzle set | Public CSV `.zst`, CC0, fields include FEN, UCI moves, rating/deviation, popularity, plays, themes, game URL and daily date | Explicit registration of decompressed CSV; streaming theme/rating selection, local attempts/statistics/mistake replay; no automatic download or Lichess result sync |

Lichess's downloaded puzzle database uses a different position convention
from the API puzzle object: its FEN is **before** the opponent's move, and the
first move in its `Moves` field is that opponent move. The second move starts
the solver's line. The current online parser follows API `PuzzleAndGame`
payloads (the supplied FEN is already the solver position, or game PGN is
advanced through the move at the zero-based `initialPly` index). Do not feed
database rows through that parser.

API documentation does not make `GET /api/puzzle/batch/{angle}` an enumeration
interface; Lichess directs bulk users to the public database. Authentication
is shared with the existing account connection. New authorizations request
`puzzle:read` and `puzzle:write` in addition to existing scopes; these puzzle
scopes are optional for existing gameplay and are not global required scopes.
The optional `racer:write` scope is requested only after the user chooses
**Create Puzzle Racer**. Existing connections can use **Authorize puzzle permissions**
in the puzzle dialog to explicitly consent to the expanded scope set. Race
creation uses the account service's reauthorization flow. Lichess still
requires the creator to join the returned race page and manually start it;
ChessBeacon does not implement timed puzzle solving or live race participation.

## Current limits and accessibility checks

This activity implements the primary puzzle workflow and the documented
race-creation handoff, but does not implement every journey in the brief.
Offline import accepts uncompressed CSV, references the selected file in place,
and does not import `.zst` files directly. The first selection for a theme and
rating range scans the CSV on a worker; later selections use the bounded sample
cache while the file signature remains unchanged.
Lichess activity pagination uses a millisecond timestamp without a unique
tie-breaker, so an unusually large group of entries sharing the page-boundary
timestamp may not all be reachable through `before` paging.
Keyboard/speech acceptance beyond the smoke run below still needs both
orientations, wrong and correct move focus, capture/check/promotion positions,
Escape, closure during pending work, and personalized-result reconciliation.
Both typed UCI and square selection support all four promotion choices. Square
selection uses an accessible choice dialog; cancelling it leaves the board and
attempt unchanged.

The online puzzle API does not supply every database field: missing opening,
popularity and rating-deviation values remain unknown. Themes are never
announced automatically before an independent attempt.

### Installed NVDA smoke run

On 2026-12-14, the built `accessibleLichess-0.1.0.nvda-addon` was installed in
NVDA 2026.3.1. NVDA reported `accessibleLichess` running and zero errors. The
Puzzles activity opened from the main menu and loaded daily puzzle `KzuXs`;
NVDA exposed the board as labeled square buttons, including piece names. At
the initial position, pressing **L** spoke “Last move: Black king from c6 to
d7,” matching the API's `lastMove` and game PGN. This verified the installed
build's initial focus, board exposure and preceding-move color for that puzzle.
It was a smoke run, not full acceptance: no personalized rated result was
submitted, and the run did not exercise a real active-game session, all special
moves, both board orientations, pending-request shutdown or the Racer race.

### Local move-resolution measurement

On the Windows development host with Python 3.13.17, 5,000 repeated SAN
resolutions of `e4` from the initial position measured 0.0087 ms median,
0.0277 ms p95 and 0.142 ms maximum for
`resolve_puzzle_move_command`. This measures local Python chess-notation
resolution only; it excludes wx rendering, keyboard dispatch, NVDA speech and
network work. Cached menu presentation, prefetched puzzle transition and
end-to-end keyboard response have not been timed, so the broader performance
targets remain unverified.
