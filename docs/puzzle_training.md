# Puzzle training

ChessBeacon's first puzzle activity reuses the vendored `python-chess` rules,
the shared HTTP transports, account service, NVDA speech coordinator, and the
same labeled 64-square control pattern used by board workspaces. Puzzle domain
code lives in `accessible_lichess.puzzles`; the native dialog is an adapter.
Lichess I/O runs on daemon workers and callbacks are fenced by the dialog's
load generation.

## Current implementation

Open **Puzzles** from the main menu. The dialog can load the public daily
puzzle, request a personalized training puzzle, or open a public puzzle ID or
`lichess.org/training/<id>` URL. Personalized training has a theme/angle combo
with common official themes plus a field for another Lichess theme slug, and
the five documented relative difficulty options. Lichess defines difficulty
relative to the signed-in player's puzzle rating, or 1500 when anonymous. The board can
be explored with labeled square controls. Select a piece and destination, or
type a UCI move such as `e2e4` in the move field. UCI notation also permits
underpromotion, for example `a7a8n`.

The board appears after a puzzle loads. Escape from an active independent
attempt asks before returning to the puzzle source picker; Escape from the
picker returns to the main menu.

ChessBeacon checks puzzle solution legality before displaying a puzzle. A
legal incorrect move leaves the position unchanged and is recorded locally;
an illegal move is not recorded. The official reply is played locally after a
correct move. Hint and solution actions mark the current session as practice.
The dialog offers progressive hints (theme, piece, source, destination, move,
then line) and solution reveal. It confirms the switch from independent solving
to practice first. Independent results from personalized training are sent once through
the documented batch submission endpoint. ChessBeacon reports rating change
only when the response includes Lichess's confirmed `ratingDiff`; a request
failure is treated as an uncertain outcome and is never automatically retried.
Daily and ID-opened puzzles currently remain local practice.

## Verified API capabilities

The current API contract was checked against the [Lichess API specification](https://github.com/lichess-org/api)
and its [puzzle endpoint definitions](https://github.com/lichess-org/api/tree/master/doc/specs/tags/puzzles).

| Capability | Official support | ChessBeacon status |
| --- | --- | --- |
| Daily puzzle | Public `GET /api/puzzle/daily` | Implemented |
| Specific puzzle | Public `GET /api/puzzle/{id}` | Implemented, including training URL parsing |
| Personalized training | `GET /api/puzzle/next` or `GET /api/puzzle/batch/{angle}`; `puzzle:read`; angle/theme, difficulty, color, and batch size (1–50) parameters | Single next puzzle implemented; no prefetch queue |
| Result and rating update | `POST /api/puzzle/batch/{angle}` with `puzzle:write`; JSON `solutions` entries include puzzle `id`, `win`, and `rated` | Single outcome implemented for unassisted personalized training; pending/uncertain callbacks are fenced |
| Attempt history | Authenticated `GET /api/puzzle/activity`, NDJSON, `puzzle:read`, `max`/timestamp pagination | Adapter can read a bounded page; no history view |
| Replay mistakes | Authenticated `GET /api/puzzle/replay/{days}/{theme}`, `puzzle:read` | Adapter only; no replay activity |
| Puzzle dashboard | Authenticated `GET /api/puzzle/dashboard/{days}`, `puzzle:read` | Adapter only; no dashboard view |
| Puzzle Storm stats | Public `GET /api/storm/dashboard/{username}`, 0–365 history days | Adapter only; no view |
| Puzzle Racer | `POST /api/racer` requires `racer:write`; `GET /api/racer/{id}` reads a race that is retained for 30 minutes | Create/read adapters only. Players join and manually start on the Lichess site; no native timed race |
| Theme catalogue | Lichess training theme catalogue and theme source XML; batch API accepts the angle string | Partial selector for common official themes plus manual slug entry; no full searchable catalogue, descriptions, or recent themes |
| Offline puzzle set | Public CSV `.zst`, CC0, fields include FEN, UCI moves, rating/deviation, popularity, plays, themes, game URL and daily date | Not implemented; no automatic download |

Lichess's downloaded puzzle database uses a different position convention
from the API puzzle object: its FEN is **before** the opponent's move, and the
first move in its `Moves` field is that opponent move. The second move starts
the solver's line. The current online parser follows API `PuzzleAndGame`
payloads (the supplied FEN is already the solver position, or game PGN is
advanced to `initialPly`). Do not feed database rows through that parser.

API documentation does not make `GET /api/puzzle/batch/{angle}` an enumeration
interface; Lichess directs bulk users to the public database. Authentication
is shared with the existing account connection. New authorizations request
`puzzle:read` and `puzzle:write` in addition to existing scopes; these puzzle
scopes are optional for existing gameplay and are not global
required scopes. Existing connections can use **Authorize puzzle permissions**
in the puzzle dialog to explicitly consent to the expanded scope set. The
Racer adapter has no UI and `racer:write` is not requested.

## Current limits and accessibility checks

This is an initial activity slice, not the complete feature described in the
implementation brief. It does not yet provide continue-training prefetch,
history/dashboard/replay screens, review/engine
handoff, local database import/history, Puzzle Storm views, or native Puzzle
Racer. It has not been manually validated under a running NVDA installation.
Keyboard/speech acceptance must check board labels after each move, both colors,
capture/check/promotion positions, focus after wrong and correct moves, Escape,
and closing while a request is pending. Typed UCI is the current promotion
choice mechanism; square-click promotion defaults to queen.

The online puzzle API does not supply every database field: missing opening,
popularity and rating-deviation values remain unknown. Themes are never
announced automatically before an independent attempt.
