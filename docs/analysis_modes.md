# View, Analyze and Play modes

ChessBeacon separates the interaction mode from the source activity (offline board, PGN, online game or spectator) and the source's fair-play capabilities.

| Mode | Behavior |
| --- | --- |
| **View** | Read-only inspection. The source game, PGN cursor, spectator cursor, clocks and online updates continue under their existing owners. |
| **Analyze** | Show an independent `AnalysisBranch` copied from the selected source position. SAN/UCI or square-selected moves change this branch only. Engine results belong to the exact branch node they searched. |
| **Play** | Accept moves only through the owning offline or authenticated online session. Historical online positions cannot submit moves; return to the latest confirmed position first. |

Type `view`, `analyze` or `play` in the board command field. View is always available. Analyze requires the same capability guard as engine search; this includes a spectator position only when the user's account has no active competitive game. A spectator never has Play permission. An active Lichess game may switch between Play and read-only View while the authenticated session and server stream remain active.

Entering Analyze while stepping through a displayed engine PV starts the branch at the PV's original source position. Returning to Analyze at the same source session and position resumes the in-memory branch tree and cursor. Changing the source position creates or resumes a different branch. Branches live for the app session; they are not written into PGN or the underlying game.
`prev` and `next` continue to navigate the source PGN or online history. From Analyze they first return to View, move the source-history cursor, and a later Analyze opens that position's own branch. The earlier position's branch remains saved for when the user returns to it.

Use `undo`, `redo`, `parent`, `root` and `back` to navigate a branch. `branch` reads the SAN moves available as child variations; `branch N` selects a child. `redo N` selects the Nth child when the current node has several continuations. `back` leaves Analyze and restores the saved source-view position, focus square and board orientation.

Engine exploration commands are documented in [branch exploration syntax](branch_exploration_syntax.md). They run off the NVDA UI thread. A source/mode/policy change cancels or suppresses stale results; a live spectator update does not replace a frozen branch. The account-wide fair-play guard remains authoritative even when the command field is used.

## Accessibility behavior

The dialog announces one mode change, keeps keyboard focus on the board square, and refreshes square names from the displayed source or branch board. SAN/UCI commands remain editable on parse or policy errors. `readline` explicitly reads the selected engine line; line completion does not speak every move automatically. `selectline N` gives a concise rank, first move, final-position evaluation and depth, and says when the PV is partial. `next line` and `prev line` step through the selected staged line on the branch; when no staged line is selected, they retain engine-PV variation navigation.

## Verification status

Pure Python tests cover mode transitions, copied branch ownership, resuming a branch, line selection/navigation, policy changes and stale engine result rejection. They do not prove wx focus or actual NVDA speech. Record live checks under a running NVDA installation in [the accessibility checklist](nvda_accessibility_test_checklist.md).
