# Keyboard commands

## Open and navigate the board

Press **NVDA+Alt+C** in any application to open the ChessBeacon main menu. Use Up/Down to choose an activity; Enter on the activity list or the Open button activates it. Tab/Shift+Tab uses native control traversal. Escape on the activity list or Open, or activate Back, to return to the previous ChessBeacon screen. F1 opens contextual help. The menu reports whether Lichess is connected and points to Play Online for sign-in or sign-out. **New offline game** opens setup and focuses the Opponent choice. Cancel returns to the offline workspace without replacing its current game or analysis state. **Review a game or analyze a position** opens a separate local board for opening a PGN or analyzing a position. Play Online focuses Connect account when signed out and Refresh games when connected. **Watch an Arena game** browses current Arena tournaments. **Browse official broadcasts** opens Lichess broadcast events, including the World Chess Championship when listed. Public events can be refreshed and locally filtered while signed out; remote search and round PGN streams require a connected Lichess account with `study:read`. The workspace exposes the chessboard as an 8×8 grid of labeled square buttons. Board commands are captured only while a board square has focus; text controls retain their normal typing behavior.

In the official broadcast browser, Enter opens the highlighted event or round, and opens a highlighted game in the read-only board. Escape or Alt+Left returns one browser level. Previous game and Next game move through the games currently visible under the active filter; use Watch selected game to open the highlighted game. Ctrl+F focuses the current page's local filter, Ctrl+R refreshes or retries, and F1 announces browser help.

| Key | Action |
| --- | --- |
| Arrow keys | Move focus to the adjacent square in the displayed board direction. Movement stops at board edges. |
| Space / Enter | Select a piece, then select a legal destination to make a local move. Select another movable piece to change the origin; activate the origin again to cancel. Choose a promotion piece when prompted. |
| O | Announce the focused square and its piece, or that it is empty. |
| C | Announce the piece captured on the last move. |
| L | Announce the last move. |
| L (focus on an engine control) | Toggle local engine analysis. The command input and other text controls keep normal typing behavior. |
| T | Announce both clocks when an online game has clock data. |
| M / Shift+M | Announce legal moves / legal captures from the focused square. |
| F | Flip board orientation. Focus stays on the same logical square; visual and Tab order follow the new orientation. |
| K, Q, R, B, N, P | Move focus to the next matching piece; repeat to cycle. Uppercase with Shift searches backward. |
| 1–8 | Move focus to that rank, keeping the current file. |
| Shift+1–Shift+8 | Move focus to files a–h, keeping the current rank. |
| Shift+A / Shift+D | Go to the previous / next PGN or online-game history move. Online history uses a separate review cursor; return to the latest position before submitting a move. |
| Page Up / Page Down | Previous / next move in the current analysis branch, or in game history when no branch moves exist. |
| Home / End (Watch Live or Official Broadcasts board) | Home returns to the latest available live position. End returns to the latest position confirmed by available PGN history. |
| X / Alt+X | Read diagonal / rank-and-file rays from the focused square. Add Shift to scan in reverse order; repeat to continue around the board. |
| I | Focus the command input. |
| Ctrl+O | Open a PGN collection for review. This gesture passes through in Watch Game. |
| Ctrl+F | Announce the current FEN, including in Watch Game. |
| V / G / Shift+G | In Analyze, request the branch evaluation / best move / apply the best move to the branch. In View, V/G read current source analysis and Shift+G explains that moves are unavailable. In eligible Play contexts, read the source analysis / submit the best move through the owning game session, subject to policy. Watch Game permits hypothetical engine moves only while Analyze is active. |
| L (engine controls focused) | Toggle local engine analysis. On a board square, L keeps its Lichess meaning and announces the last move. In text controls, L is ordinary text. |
| Z | Toggle ChessBeacon's local engine analysis while the board or an engine control has focus. ChessBeacon maps this key to local analysis because it does not provide Lichess server analysis. |
| Alt+Shift+A / Alt+Shift+D | In Analyze, step through a selected staged line or cycle the active branch's engine candidates. In View and Watch Game, cycle current engine candidates. |
| Escape | Leave a line preview from a focused square, return from command input to the board, or open the main menu when already on the source board. |
| Alt+1 through Alt+8 | Open that returned line rank from the board. Ranks above 8 remain available through `selectline N`. |

In **Analyze** mode, square-selected and SAN/UCI moves change only the copied analysis branch. `Z` toggles automatic analysis for that branch; branch changes restart its search, and results are shown in the candidate list. Candidate selection opens a temporary PV; previous/next PV movement and square inspection stay on that temporary board until you return to the branch position. `insertline` explicitly copies the selected engine line into the persistent branch at its captured starting node. In **View**, policy-authorized engine lines can also be explored temporarily without entering Analyze or changing source history. `Shift+G` applies the best move to the branch only. `Shift+A` / `Shift+D` always navigate source history. In Analyze those shortcuts preserve the current branch and switch to the branch for the newly selected position; a boundary attempt does not change mode or cancel work. Online history is View-only; returning to the live position restores Play when the server source confirms it is current. In **Play**, moves go through the owning offline or authenticated online game session, and the submission source rechecks Play mode and position freshness. **View** is otherwise read-only. A loaded PGN remains read-only outside its analysis branch; move-history navigation does not alter the active game. If account policy revokes engine access, in-flight searches and cached engine recommendations are cleared while user-created branch moves remain. Focus changes speak the focused square; board edges, orientation changes, unavailable actions, and policy denials receive explicit feedback.

## Offline game controls

The labeled **Offline chess** buttons do not add board-key shortcuts. They remain separate from command text entry and include:

- **New game…**: choose a freeform analysis board, local players or a UCI opponent; game settings include your color or random, engine strength, optional clock/increment, player names and auto-flip.
- **Pause / resume**, **Undo turn**, **Resign**, **Restart**, **Claim draw**, and **Retry engine**: use the actions available for the current session. Engine-game undo removes the latest complete player/engine turn when possible. Retry appears after an engine failure pauses the game.
- **Save PGN…**: write a game to a user-selected `.pgn` file.
- **Review PGN…**: select a game from a possibly multi-game PGN collection. Invalid entries are reported separately and do not damage the current game.
- **Resume PGN…**: resume an unfinished local game. A resumed game starts paused and its clock remains paused until resumed.
- **Return to game**, **Read status**, **Read clock**, and **Read last move**: inspect or return to the active session. Clock refreshes do not speak every second; short-time warnings are emitted once at configured thresholds.

When replacing a changed game or closing the dialog, choose Save, Discard, or Cancel. File reading and writing run in background workers. The board can be reviewed without replacing the current session.

The New Game dialog gives each choice and text/spin control an accessible name. After starting a game, focus returns to the selected board square.

## Command input

Press **I**, type one command, then press Enter. Escape returns to the selected board square.

| Command | Action |
| --- | --- |
| `b` / `board`; `b e4` / `board e4` | Focus the current square, or jump to square e4. |
| `p N` / `p n` | List white knights / black knights. Use any piece letter `KQRBNP`; uppercase means white, lowercase means black. |
| `p A` / `p a` | List all white / black pieces. |
| `s 1` | Read rank 1. |
| `s a` | Read file a. |
| `c` / `clock` | Read available current clocks, or the recorded historical clock at the reviewed ply. |
| `clock live` | Read the latest live clock reading while reviewing a historical position. |
| `l` / `last` | Announce the last move. |
| `o` | Announce the online opponent name; its rating is unavailable in ChessBeacon's current data. |
| `e4`, `Nf3`, `nf3`, `bc4` | Play a legal SAN move on the current board. Piece letters are accepted in either case; the board resolves lowercase input against legal moves. This includes captures, disambiguation, check/checkmate suffixes, promotions, and `o-o` / `o-o-o` castling. If lowercase text could name more than one legal move, ChessBeacon asks for standard SAN capitalization. |
| `e2e4`, `a7a8n` | Play a legal UCI move; promotion suffixes `q`, `r`, `b`, or `n` are supported. |
| `eval`, `best`, `best N` | In eligible analysis, announce the current engine evaluation / best move. `best 2` reads the second candidate returned for the current position; N can be 1–128 and is limited by configured MultiPV. |
| `prev`, `next` | Navigate one move backward / forward in PGN or online-game history. |
| `prev line`, `next line` | In Analyze, step backward/forward through the selected staged line; otherwise select the previous / next engine PV variation. |
| `view`, `analyze`, `play` | Switch interaction mode. Analyze creates or resumes a separate branch; View is read-only; Play routes moves through the owning game session. |
| `line 2>1(4)`, `nextline 1(4)` | Search a rank path on successive positions, then search the remaining continuation. With a line preview open, the search starts at the displayed ply instead of the original position. The `m` suffix counts full moves, e.g. `line 1(4m)`. |
| `lines 4(8)` | Explore up to four returned MultiPV candidates for eight plies, with a separate final-position evaluation per line. |
| `selectline 2`, `readline` | Select an available engine choice, or open the selected line in NVDA's browseable move list (previous moves under one heading, the line under another, with a Copy button). N is validated against the engine lines actually returned, not a fixed four-choice limit. Each list item names the moving color and move number, for example "2. White knight to f3". Selection announces a concise summary only. |
| `branch`, `branch 2`, `redo [N]` | Announce numbered saved alternatives as natural move descriptions, select one, or continue through the preferred branch. N is validated against the children actually available at the current branch position. |
| `parent`, `root`, `undo`, `redo`, `back` | Navigate the analysis tree; `back` restores the saved View position. |
| `help`, `help <topic>`, `help all` | Read command topics, detailed syntax for one topic, or every documented example. |

Enter submits the command once and keeps focus in the command field. Accepted commands clear the field according to their result policy; rejected commands keep the original text editable and speak a useful error, so a small syntax mistake does not require retyping. Escape returns to the board. Online moves still wait for server confirmation before changing the board. A server confirmation or rejection leaves any new text you have typed in the field.

## Engine analysis controls

Use the labeled controls in the **Engine analysis** section or the shortcuts and typed commands above. Choose an installed UCI executable with Browse or enter its path, set Threads, Hash, candidate count, time or depth/nodes, PV length, exploration per-calculation and total seconds, and speech verbosity, then activate **Analyze current position** or focus an engine control and press **L**. This enables automatic analysis of each current eligible position. **Stop analysis** is enabled only while automatic analysis, a branch search, exploration or an active calculation can be cancelled, and **L** in engine controls toggles it. **Read status** announces the current service state; **Read settings** announces the effective limits, exploration budgets, prefetch state and any requested option the engine does not advertise. V/G requests made during a search are spoken when its result arrives. Evaluation and best-move commands require a current result and pass the controller's fair-play capability checks. Analysis is allowed on the freeform analysis board, completed-game review, and a paused engine-opponent practice game; it is denied during local human-vs-human games even when paused.

When analysis completes, the dialog announces the candidate count and the first choice, including the moving color. While automatic analysis is enabled, a move or history-position change cancels the old search and starts a new search for the new position. The candidate list contains only lines returned by the engine. Select a candidate to view its temporary position. **Previous engine move**, **Next engine move** and **Return to starting position** appear only while an engine line is open, and each direction is enabled only when that step is available. Use them to step through the line, and focus a square button or press O to inspect the temporary board. Backward/forward line steps report the resulting position, and returning to the start says "Starting position of this engine line." **Escape** with a square focused, **Return to starting position**, or `returnline` restores the original review position and square. If the underlying position changes, the old candidates and PV are rejected. In Analyze mode, `line`, `lines` and `nextline` run staged searches in the separate branch; `selectline` reports the choice, first move and final-position evaluation and says when only part of the line was found, while `readline` opens the move list window and says "Move list opened." Exploration bounds are 1–4 root candidates, 1–8 rank selectors and 1–20 plies; `selectline` is validated against the engine candidates actually returned. See [branch exploration syntax](branch_exploration_syntax.md).

Engine settings are saved in NVDA's user configuration. The engine executable is external; ChessBeacon does not bundle, download or install it. See [the engine integration guide](engine_integration.md) for setup, score, fair-play and manual-test details.

In **Play Online**, the account section provides **Connect account**, **Disconnect and log out**, and **Refresh games**. Connect opens the existing Lichess OAuth PKCE flow in the browser and uses Windows Credential Manager for token storage; ChessBeacon never asks for a Lichess password or announces a token. The status and main menu show the connected username. Disconnect revokes and clears access, but the request is refused while an online game is actively playing; finish or resign first. The page lists challenges and ongoing games, and provides clock reading, draw controls, resignation, and completed-game import/save. Draw and resignation controls appear only while an online game is active; Accept draw and Decline draw appear only for an opponent's incoming offer. Accept and Decline bind to a selected incoming challenge, while Cancel outgoing binds to a selected outgoing challenge. Square selection works on an active online board; selected moves are submitted to Lichess and the board changes only when the game stream confirms them. Type SAN or UCI in the command field to submit a move online. Network operations run in the background, and an incoming move does not change keyboard focus. Multiple opponent moves arriving together are announced as one catch-up summary, with one sound for the latest confirmed move. When reviewing history or analyzing a detached position, live moves do not change the displayed board or interrupt with move feedback. Your active online games, including correspondence games, deny engine assistance. Offline play and Review & Analyze use separate boards. The `c`/`clock`, `l`/`last`, and `o` commands work in the command field; `o` cannot report a rating.

Watch Live and Official broadcasts show this same account status and the same explicit **Connect account** / **Disconnect and log out** actions, so a username never replaces the connect action. Tab/Shift+Tab reaches these controls in the normal wx order, and Enter/Space invokes them. Account changes appear in open spectator dialogs without reopening them. Disconnect remains blocked while a competitive game is active; a failed remote revocation is reported as signed out on this device when local credentials have been cleared.

### Watch Live tournaments and games

Choose **Watch Live** from the main menu, select one of the currently running Arena tournaments, and activate **Load games**. The accessible game list contains only games whose Lichess status is `started`; choose one and activate **Watch selected game**. The board workspace remains separate from the ordinary board and the main menu. The selected game uses Lichess's unauthenticated public game stream, which is delayed by three plies while the game is ongoing. Player names, ratings when provided, status, available clock values and the latest server-confirmed position are shown. No moves can be submitted from this workspace.

The watcher offers First position, Previous move, Next move, Latest history and Return to Live controls. **Save available PGN** is enabled only after exportable history has loaded. It requests the game's PGN in the background for history. History is enabled only after the PGN parses and contains the latest server-confirmed position; navigation stops at that confirmed position. If history is unavailable or cannot be reconciled, only confirmed stream positions are shown, and no missing moves are inferred. `Shift+A` / `Shift+D` or `prev` / `next` navigate loaded history. **Home**, `live`, or `return live` returns the board to the latest available spectator position. Type `sync` or `status` to hear whether the board follows that position, how many plies behind it a reviewed position is, and whether the stream is synchronized. **End** returns to the latest confirmed PGN position. `C` reports whether the last confirmed move captured a piece even if PGN history is unavailable; `T` reads the historical clock at the reviewed ply when `%clk` was recorded, and `clock live` reads the latest clock while reviewing. `Ctrl+F` reads the viewed FEN. Public spectator readings identify the three-ply delay and are not represented as exact running clocks. `V`, `G`, `Alt+Shift+A/D`, and `eval` / `best` analyze the currently viewed public position only when the account-wide fair-play guard permits; engine assistance is disabled while the user is in any active competitive game. `stop` cancels analysis. `view` and `analyze` switch between source inspection and the copied hypothetical branch; in Analyze, `Z` toggles branch analysis and `Shift+G` appends the best move to that branch. Analyze moves never submit to Lichess. Incoming live updates continue separately from history and analysis navigation, and never replace an open branch or move keyboard focus. Single moves are announced only when visibly following live on a synchronized stream with one new ply; reconnects and multi-ply catch-ups announce one concise latest confirmed position, while repeated/metadata-only updates and unsolicited move speech during history, analysis, or engine preview are suppressed. Board-edge attempts and board flips are spoken; changed square focus is announced by its accessible name.

Watch Game supports standard chess. The public stream and PGN export can be delayed; “live” means the latest position Lichess has made available, not necessarily the current board on the playing site. Network access is optional; offline boards and PGN review remain available without it.

### Official Lichess broadcasts

Choose **Official broadcasts** from the main menu. Refresh loads Lichess's public official-event index; the **Filter events** field searches that loaded list locally, with event status and sort controls, so discovery does not require sign-in and does not interrupt an already loaded round. Use the separate **Search Lichess** field and activate **Search all broadcasts** for older or non-featured events such as a World Chess Championship edition. Search results are paged using Lichess's returned page links and the submitted search text, even if you edit the field before paging. `Ctrl+F` focuses the current page filter; `Ctrl+R` refreshes or retries; F1 reads browser help. Highlight an event and press Enter or activate **Open selected event** to commit it and load complete round details when the list is only a preview. The Rounds page has text, status and sort controls. The Games page filters by either player and supports status and sort controls. Connect account starts browser authorization when needed. The additional `study:read` scope is used for broadcast search, event and round details, round PGN export, and live PGN updates. Highlight a round and press Enter or activate **Load selected round games**; completed rounds load their PGN without a persistent stream, while live or upcoming rounds open the round stream. Use **Export round PGN** to save a round to a file. The game list updates in the background. Select a game and activate **Watch selected game** (or press Enter on a game list item) to review its read-only board. `Shift+A/D`, `Home`, and `End` navigate its available history and latest update: **Home** (or `live`) returns to the latest confirmed broadcast position, and **End** jumps to the end of available PGN history. The board opens in **View** and follows confirmed moves. Enter **Analyze** to explore a separate branch. If a temporary connection error interrupts the round stream, ChessBeacon tries to reconnect in the background while keeping the last confirmed position available. When the stream ends or retries are exhausted, use **Retry broadcast** in the watcher. No moves can be submitted. Arena games remain in **Watch Live**.

Online play currently supports standard chess and direct challenges. Puzzles and network matchmaking are not implemented. Watch Live covers Arena tournaments, and Official broadcasts is a separate read-only browser. See [the Lichess Blind Mode tutorial](https://lichess.org/page/blind-mode-tutorial) for the reference interaction model.

The **Broadcast command** field accepts `events [live|upcoming|completed] [text]`, `player <name> [color white|black]`, `games [unfinished|white won|black won|draw]`, `round <id|name|number|latest>`, `sort recent`, and `open <Lichess URL>`. These commands update the same browser filters or navigation actions as the controls. **Recently watched** restores a saved game identity. **Event details** reads longer tournament metadata only when requested.

The **Offline game** controls create a local or engine-opponent game, pause/resume, undo, resign, restart, claim an available draw, save a PGN, and load a PGN collection for review or resume. Control availability follows the session's own action state: resign and undo are disabled once they no longer apply, Retry engine appears only after an engine-opponent failure, and Save PGN is enabled only for a played non-analysis game. New Game settings include player color (including random), engine strength, optional time and increment, player names and board auto-flip. A restored game starts paused; offline time does not run while ChessBeacon is closed. After choosing **against engine**, the game starts in Play automatically. Select a piece and destination with Space/Enter, or type SAN/UCI in the command field; both paths submit the human move through the offline game session, and the engine starts its reply automatically. The user does not need to type `play`. The freeform analysis board remains available separately. Online games use Lichess clocks and server-confirmed moves. The Settings activity hides the chessboard and its shortcuts; normal control keys, F1 help and Escape back to the main menu remain available.

See [the shortcut compatibility matrix](lichess_keyboard_compatibility.md) for context-specific support and unsupported Lichess commands, and the [Lichess Blind Mode tutorial](https://lichess.org/page/blind-mode-tutorial) for the reference interaction model.


### Position inspection

With **Command input** focused, press **Enter** to execute a command. Accepted commands clear the field according to their result policy; rejected commands keep the text editable so you can correct it. Focus stays in the command field except for `b` or `board` (and `b <square>` or `board <square>` where supported), which moves focus to the current or requested board square. Press **Alt+Up** or **Alt+Down** to recall accepted commands from this board session. **Escape** clears the field and returns focus to the board. Type `help` for topics, `help <topic>` for syntax, or `help all` for every documented example.

Enter these commands in the board command field to inspect the displayed source, analysis branch, or preview. They use the same account fair-play guard as engine analysis and compute their results from the board.

| Command | Result |
| --- | --- |
| `value d5` | Conventional material points, legal move count for the side to move, attackers, defenders, and pin status. |
| `threats d5` | Geometric attackers and defenders, legal captures against the piece by the side to move, and pin status. |
| `mobility d5` | Legal moves when the piece is on the side to move, plus geometric attacks and pin status. |
| `compare d5 f3` | The same activity summary for both pieces. |
| `pieces` | Piece counts by color and counts of pinned and undefended attacked pieces. |
| `weakpieces` | Potential vulnerabilities based on the attacked and undefended heuristic, excluding kings. |

Geometric attacks include attacks from pinned pieces. Legal moves obey turn, pins, check, and king safety. Conventional material points and the vulnerability heuristic are independent of engine evaluation.

`threats` reports legal captures against the selected piece and any immediate legal recaptures on each capture destination. This includes en passant, where the captured pawn occupies a different square. These are chess-rule facts about one exchange step. Geometric attackers can still be listed when a pin prevents a legal capture.


### Game history and engine moves

On Review & Analyze, Watch Live, and Official Broadcast boards, use the **Previous game move** and **Next game move** buttons to step through moves actually played. Their availability follows the active source's history cursor; first/latest controls disable at the corresponding boundary. **Page Up** and **Page Down** step through the current analysis branch when it contains hypothetical moves, or through game history otherwise. For the selected engine preview, use **Ctrl+Page Up** and **Ctrl+Page Down** or the **Previous engine move** and **Next engine move** buttons. The `prev` and `next` commands navigate game history; `prev line` and `next line` navigate engine previews. Engines and history are available when their respective source and analysis permissions allow.

The shared **Settings** page also contains sound enable/theme/volume controls, custom pack selection, preview, and optional history, hypothetical, variation, game-result and low-time playback switches. These native controls update saved preferences immediately and remain independent of move-speech verbosity. See [board sound architecture](board_sound_architecture.md).
