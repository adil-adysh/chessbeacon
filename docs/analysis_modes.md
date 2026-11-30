# View, Analyze and Play modes

ChessBeacon separates the interaction mode from the source activity (offline board, PGN, online game or spectator) and the source's fair-play capabilities. `InteractionMode` and command contracts are owned by the pure-Python `application` package; the previous controller import paths remain compatibility exports during migration.

`BoardWorkspaceSession` is the shared application dispatcher for the PGN/offline and spectator workspaces. It applies mode changes, hypothetical branch moves, branch navigation, staged-line selection/read/step/insertion, branch evaluation requests and analysis stop requests. It exposes immutable revisioned workspace snapshots and command/lifecycle events. Source history, live-follow behavior, real-game moves, clocks, network work, board rendering and speech remain behind the source-specific adapter callbacks.

| Mode | Behavior |
| --- | --- |
| **View** | Read-only inspection. The source game, PGN cursor, spectator cursor, clocks and online updates continue under their existing owners. |
| **Analyze** | Show an independent `AnalysisBranch` copied from the selected source position. SAN/UCI or square-selected moves change this branch only. Engine results belong to the exact branch node they searched. |
| **Play** | Accept moves only through the owning offline or authenticated online session. Historical online positions cannot submit moves; return to the latest confirmed position first. |

Type `view`, `analyze` or `play` in the board command field. View is always available. Analyze requires the same capability guard as engine search; this includes a spectator position only when the user's account has no active competitive game. A spectator never has Play permission. An active Lichess game may switch between Play and read-only View while the authenticated session and server stream remain active.

Entering Analyze while stepping through a displayed engine PV starts the branch at the PV's original source position. Returning to Analyze at the same source session and position resumes the in-memory branch tree and cursor. Changing the source position creates or resumes a different branch. Branches live for the app session; they are not written into PGN or the underlying game.
`prev` and `next` continue to navigate the source PGN or online history. From Analyze the shared dispatcher first returns to View, then asks the source adapter to move its cursor; a later Analyze opens that position's own branch. The earlier position's branch remains saved for when the user returns to it. A branch must belong to the current source session and remain registered under its stable source-position key. Live source updates can advance the source cursor while the displayed branch remains frozen and usable; explicit history navigation leaves Analyze before moving that cursor.

Use `undo`, `redo`, `parent`, `root` and `back` to navigate a branch. `branch` reads the SAN moves available as child variations; `branch N` selects a child. `redo N` selects the Nth child when the current node has several continuations. `back` leaves Analyze and restores the captured source cursor, focus square and board orientation. View restoration is covered for both PGN and spectator sources.

Engine exploration commands are documented in [branch exploration syntax](branch_exploration_syntax.md). Policy-authorized engine lines can be selected, read and stepped temporarily in either View or Analyze. `EngineLineViewer` owns this copied-board cursor; it does not create branch nodes or change the game. `AnalysisWorkspace` owns persistent hypothetical trees. Use `insertline` while in Analyze to explicitly copy the selected line into the branch at the captured analysis node; the operation validates the whole line and reuses matching child moves. The shared `PolicyService` supplies decisions and stable denial reasons to each source and action boundary. A source/mode/policy change cancels or suppresses stale results, including a canceled callback that arrives after a new search for the same FEN; a live spectator update does not replace a frozen branch. Account activity that is unknown or contains any active competitive game denies engine work across retained workspaces until authoritative account refresh confirms the state.

## Accessibility behavior

The dialog announces one mode change, keeps keyboard focus on the board square, and refreshes square names from the displayed source, temporary line or branch. SAN/UCI commands remain editable on parse or policy errors. Analyze moves from a historical source change only its copied branch; historical Play moves remain blocked. `readline` explicitly reads the selected engine line; line completion does not speak every move automatically. `selectline N` gives a concise rank, first move, final-position evaluation and depth, and says when the PV is partial. `next line` and `prev line` step through the temporary line without moving the persistent branch cursor. `insertline` is the only command that copies it into the branch.

## Verification status

Pure Python tests cover mode transitions, copied branch ownership, resuming a branch, line selection/navigation, policy changes and stale engine result rejection. They do not prove wx focus or actual NVDA speech. Record live checks under a running NVDA installation in [the accessibility checklist](nvda_accessibility_test_checklist.md).
