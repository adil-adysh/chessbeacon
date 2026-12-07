# View, Analyze and Play modes

ChessBeacon separates the interaction mode from the source activity (offline board, PGN, online game or spectator) and the source's fair-play capabilities. `InteractionMode` and command contracts are owned by the pure-Python `application` package; the previous controller import paths remain compatibility exports during migration.

`BoardWorkspaceSession` is the shared application dispatcher for the PGN/offline and spectator workspaces. It applies mode changes, hypothetical branch moves, branch navigation, staged-line selection/read/step/insertion, branch evaluation requests and analysis stop requests. It exposes immutable revisioned workspace snapshots and command/lifecycle events. Source history, live-follow behavior, real-game moves, clocks, network work, board rendering and speech remain behind the source-specific adapter callbacks.

| Mode | Behavior |
| --- | --- |
| **View** | Read-only inspection. The source game, PGN cursor, spectator cursor, clocks and online updates continue under their existing owners. |
| **Analyze** | Show an independent `AnalysisBranch` copied from the selected source position. SAN/UCI or square-selected moves change this branch only. Engine results belong to the exact branch node they searched. |
| **Play** | Accept moves only through the owning offline or authenticated online session. Historical online positions cannot submit moves; return to the latest confirmed position first. |

Activity selection resolves a default mode against the incoming source before replacing workspace state: local human and engine games use Play, a freeform analysis board and eligible PGN/spectator/broadcast sources use Analyze, and unavailable Analyze requests fall back to View. Online games remain in View until the server has supplied the first authoritative position; once synchronized, the source resolves to Play. Play describes the game workflow and can remain selected while a game is paused or waiting for an engine; the session owner still decides whether a move can be accepted.

Type `view`, `analyze` or `play` in the board command field. View is always available. Analyze requires permission to edit a hypothetical branch; an engine executable is not required. Engine evaluation and recommendations are checked separately. A spectator never has Play permission, and a spectator branch is unavailable for a game ChessBeacon identifies as your own active online game. An active Lichess game may switch between Play and read-only View while the authenticated session and server stream remain active.

Entering Analyze while stepping through a displayed engine PV starts the branch at the PV's original source position. Returning to Analyze at the same source session and position resumes the in-memory branch tree and cursor. Changing the source position creates or resumes a different branch. Branches live for the app session; they are not written into PGN or the underlying game.
`prev` and `next` continue to navigate the source PGN or online history while Analyze is active. A successful move cancels work tied to the previous displayed position, preserves its branch, advances the source cursor, and activates the branch keyed to the new source identity and position. Returning to a prior position restores its in-memory branch and cursor. A failed boundary move leaves the active branch, temporary line and pending work untouched. Online history is View-only: moving away from the live position switches Play to View, and `live` returns to Play only after the source confirms the current live position. Live spectator updates advance the source cursor independently while the displayed branch remains frozen and usable.

Use `undo`, `redo`, `parent`, `root` and `back` to navigate a branch. `branch` reads the SAN moves available as child variations; `branch N` selects a child. `redo N` selects the Nth child when the current node has several continuations. `back` leaves Analyze and restores the captured source cursor, focus square and board orientation. View restoration is covered for both PGN and spectator sources.

Engine exploration commands are documented in [branch exploration syntax](branch_exploration_syntax.md). Policy-authorized engine lines can be selected, read and stepped temporarily in either View or Analyze. `EngineLineViewer` owns this copied-board cursor; it does not create branch nodes or change the game. `AnalysisWorkspace` owns persistent hypothetical trees. Use `insertline` while in Analyze to explicitly copy the selected line into the branch at the captured analysis node; the operation validates the whole line and reuses matching child moves. The shared `PolicyService` supplies decisions and stable denial reasons to each source and action boundary. A source/mode/policy change cancels or suppresses stale results, including a canceled callback that arrives after a new search for the same FEN; a live spectator update does not replace a frozen branch. Engine access for offline play, PGN review, and public spectator positions does not depend on account sign-in or account activity freshness. The engine remains unavailable in the user's own active or correspondence game context. Ordinary public spectator branches are independent of account activity.

## Source replacement and availability

When an activity installs a source, it supplies one immutable `WorkspaceSourceBinding` containing its reader, optional history/move owners, default-mode intent and readiness to enter Play. The workspace validates identity, readiness and the freshly resolved mode before it cancels old analysis or replaces source state. A rejected binding leaves the previous source and analysis branch installed.

`BoardWorkspaceSession.availability()` returns the current source position and revision, policy revision, interaction mode, enabled operations and stable denial reasons for presentation. Board navigation stays available even when engine work is denied. History navigation, hypothetical editing, engine analysis and real moves have separate affordances. The snapshot is only for control state and help text; command dispatch and the owning session recheck authorization and current position before performing the action. In particular, Play readiness can remain true while a paused game's current position is not writable.

From **Play Offline**, the existing New Game dialog opens directly. Choose a human or engine opponent and confirm; an engine-opponent game starts in Play automatically. Make a move by selecting its origin and destination on the board, or by typing SAN/UCI. Both paths use the same workspace move command and submit through the offline session owner. The engine opponent responds through its separate `play()` request; no `play` mode command is needed. When Play is unavailable, a real move is rejected by the source owner without changing the game. Online move requests keep their worker-backed path and server confirmation lifecycle.

## Accessibility behavior

The dialog announces one mode change, keeps keyboard focus on the board square, and refreshes square names from the displayed source, temporary line or branch. SAN/UCI commands remain editable on parse or policy errors. Analyze moves from a historical source change only its copied branch; historical Play moves remain blocked. `readline` opens the selected engine line in NVDA's browseable move list, with the moves already played as one heading and the line as another; line completion does not speak every move automatically. `readline details` still speaks the per-decision report. `selectline N` gives a concise choice, first move, evaluation and depth, and says when only part of the line was found. `next line` and `prev line` step through the temporary line without moving the persistent branch cursor. `insertline` is the only command that copies it into the branch.

### Speech language

Move speech is generated by one formatter, `presentation/move_speech.py`, from the facts a `MoveRecord` carries. Every standalone move announcement names the moving color, and castling, capture, en passant, promotion, check and checkmate each appear once. Engine lines are replayed from the exact analysed position, so a line starting on Black or on move 25 is numbered and colored correctly. Evaluations are spoken as advantage bands ("White has a small advantage"), with pawn estimates only when you ask for the evaluation directly.

Normal announcements avoid engine jargon: use "move N of this line", "second choice" and "suggested line". The advanced report (`readline details`) keeps depth, score and search provenance. Errors are mapped to short explanations; hand-written validation messages are passed through unchanged, and internal exception text is logged rather than spoken.

Verbosity has three levels, shared by every move announcement: minimal ("White knight to f3"), standard ("White knight from g1 to f3") and detailed ("Move 12, White knight from g1 to f3").

Speech priority is inferred from the interaction: your queries are immediate, game moves are normal, and background engine or connection progress is low and does not interrupt a query you just made. The same `FeedbackKind` mapping is used by both board workspaces.


## Verification status

Pure Python tests cover mode transitions, copied branch ownership, resuming a branch, line selection/navigation, policy changes and stale engine result rejection. They do not prove wx focus or actual NVDA speech. Record live checks under a running NVDA installation in [the accessibility checklist](nvda_accessibility_test_checklist.md).
