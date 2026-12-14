# Keyboard commands

Pressing **NVDA+Alt+C** again reuses the existing ChessBeacon main menu.
While a ChessBeacon modal dialog is open, the shortcut brings that dialog forward.

## Puzzles

Choose **Puzzles** from the main menu. Use Daily puzzle, Continue training, or
Open ID. Set a Lichess theme/angle and relative difficulty under Choose
training; those choices are saved for the next visit. Continue training is
focused when the activity opens. The labeled puzzle board supports spatial
arrow navigation and Space/Enter to select a piece and destination. Press
**I** to focus the unified move or command input. It accepts SAN (such as
`Nf3`) and UCI (such as `e2e4` or `a7a8n` for underpromotion), plus shared
View-mode board, piece, rank/file, status, context, last-move, move-history and
deterministic inspection commands. Engine commands are unavailable in puzzle
training. Accepted typed moves leave focus in the input.
From a board square, Tab moves directly to move or command input; Shift+Tab
moves to Puzzle selection. Arrow keys navigate among board squares.
Choose training includes an opt-in **Automatically load next puzzle after an
independent success** setting, off by default. It advances after a successful
independent solve, but never after a mistake, assistance, or a practice retry.
When the next puzzle is already prefetched, **Ctrl+Enter** opens it immediately;
if the batch is still loading, that Next request completes automatically.

While a square has focus, **H** requests a hint, **Shift+H** reveals the
solution, **Ctrl+R** retries as practice, **Ctrl+Enter** loads the next puzzle,
and **Ctrl+I** reads non-solution puzzle information. **F1** reads contextual
help; **Escape** from an unfinished eligible attempt asks before returning to
puzzle selection, and Escape from the picker returns to the main menu. **Shift+M**
reads legal captures from the focused square. After solving, assistance, or
solution reveal, choose **Review and analyze** to open the solution and legal
failed attempts in the shared analysis workspace; **Return to puzzle** restores
the same training session and focus. Current limits are listed in
[puzzle training](puzzle_training.md).
After **Show solution**, Page Up/Down steps backward/forward through the
revealed line, Home/End jumps to its first/last position, and **L** repeats the
move at the displayed solution position. Type `readmoves` for the complete
described line.
While the puzzle board has focus, **Ctrl+F** reads the current FEN. Context
buttons copy the FEN or puzzle URL, open the puzzle on Lichess, and open its
original game when the source game ID is available.

The puzzle picker also offers **Import offline CSV**, **Offline practice**, and
**Local performance and mistakes**. Import a decompressed Lichess puzzle CSV,
then choose a rating range for offline practice; the selected theme is shared
with online training. Local results remain on this device and do not change a
Lichess rating. The offline dataset is selected and browsed in background
workers; no puzzle database scan runs on the NVDA UI thread. **Open Puzzle
Racer on Lichess** is a clearly labeled website handoff because the documented
API does not expose native race solving or timing.
Local history distinguishes untouched openings, explored skips, independent
solves, completions after an incorrect legal move, and assisted solves.
Untouched openings are excluded from attempt and accuracy totals. Skipping a
puzzle does not erase an earlier mistake that is still eligible for replay.
Retry starts a fresh practice attempt while retaining the original independent
result and legal incorrect moves for review.
Older local history cannot distinguish a legal error from an unfinished exit;
those entries are reported as unknown and are not replayed as verified mistakes.

## Open and navigate the board

Press **NVDA+Alt+C** in any application to open the ChessBeacon main menu. Use Up/Down to choose an activity; Enter on the activity list or the Open button activates it. Tab/Shift+Tab uses native control traversal. Escape or **Close menu** dismisses the main menu from any control. Use **Return to previous activity** to resume a ChessBeacon screen when available. F1 or Help opens contextual help in the native read-only viewer (arrow keys read lines, Tab reaches Copy all or Close, Escape closes and returns focus). The menu shows centralized Lichess account status; open **Chess engines** to download Stockfish, register local UCI engines, configure per-engine settings, and choose default analysis/opponent engines, **Lichess account** for sign-in, verification status, or sign-out. **My games** browses locally cached and incrementally synchronized Lichess games with filters, search, PGN save, and review without needing game IDs. **New offline game** opens setup and focuses the Opponent choice. Cancel returns to the offline workspace without replacing its current game or analysis state. **Review a game or analyze a position** opens a separate local board for opening a PGN or analyzing a position. Play Online loads ongoing games and challenges automatically when signed in, with optional Refresh. **Watch an Arena game** browses current Arena tournaments. **Browse official broadcasts** opens Lichess broadcast events, including the World Chess Championship when listed. Cached and public events can be browsed and locally filtered while signed out; remote search and round PGN streams use the central Lichess account session (`study:read`) and automatically resume after sign-in. The workspace exposes the chessboard as an 8×8 grid of labeled square buttons. Board commands are captured only while a board square has focus; text controls retain their normal typing behavior.

In the official broadcast browser, Enter opens the highlighted event or round, and opens a highlighted game in the read-only board. Escape or Alt+Left returns one browser level. Previous game and Next game move through the games currently visible under the active filter; use Watch selected game to open the highlighted game. Ctrl+F focuses the current page's local filter, Ctrl+R refreshes or retries, and F1 opens browser help in the native read-only viewer.

| Key | Action |
| --- | --- |
| Arrow keys | Move focus to the adjacent square in the displayed board direction. At an edge, focus stays on the current square and a boundary cue plays. With sounds muted, NVDA speaks the edge. |
| Space / Enter | Select a piece, then select a legal destination to make a local move. Select another movable piece to change the origin; activate the origin again to cancel. Choose a promotion piece when prompted. |
| O | Announce the focused square and its piece, or that it is empty. |
| Shift+O | Read tactical facts about the focused square. Press again quickly on the same position for a detailed report; OS key auto-repeat is ignored. This uses local chess calculations and does not start engine analysis. With a piece selected, it inspects the legal move to the focused destination; promotion destinations ask you to choose a piece first. |
| C | Announce the piece captured on the last move. |
| L | Announce the last move. |
| L (focus on an engine control) | Toggle local engine analysis. The command input and other text controls keep normal typing behavior. |
| T | Announce both clocks when an online game has clock data. On a watched broadcast or Arena game the clock label counts the side to move down locally between server updates, while T reads the reviewed position's confirmed clock. |
| M / Shift+M | Announce legal moves / legal captures from the focused square. |
| V / G / Shift+G | Ask for the displayed position's evaluation / best move / apply the best move. Shift+G creates a hypothetical branch in eligible View positions, adds one move in Analyze, and follows the existing permitted move behavior in Play. |
| Z | Toggle continuous engine analysis for the displayed position. |
| Alt+1–Alt+8 | Open the selected engine candidate at its first move. While its preview is open, another rank selects from the same candidate origin when available. |
| F | Flip board orientation. Focus stays on the same logical square; visual and Tab order follow the new orientation. |
| K, Q, R, B, N, P | Move focus to the next matching piece; repeat to cycle. Uppercase with Shift searches backward. |
| 1–8 | Move focus to that rank, keeping the current file. |
| Shift+1–Shift+8 | Move focus to files a–h, keeping the current rank. |
| Shift+A / Shift+D | Step backward / forward through original game history. NVDA speaks the crossed move's number, side, and selected wording while the directional cue plays when enabled. Backward steps speak the move just crossed. At either end, a boundary cue plays. Online history uses a separate review cursor; return to the latest position before submitting a move. |
| Page Up / Page Down | Previous / next move in the current analysis branch, or in game history when no branch moves exist. |
| Home / End (Watch Live or Official Broadcasts board) | Home returns to the latest available live position and its live clocks. End returns to the latest position confirmed by available PGN history, with that position's confirmed historical clocks; it stays pinned until you press Home or Return to Live. |
| X / Alt+X | Read diagonal / rank-and-file rays from the focused square. Add Shift to scan in reverse order; repeat to continue around the board. |
| I | Focus the command input. |
| `context` command | Read the displayed mode and position, including candidate or hypothetical progress and automatic analysis state. `where` is an alias. This is read only. |
| Ctrl+O | Open a PGN collection for review. This gesture passes through in Watch Game. |
| Ctrl+F | Announce the current FEN, including in Watch Game. |
| L (engine controls focused) | Toggle local engine analysis. On a board square, L keeps its Lichess meaning and announces the last move. In text controls, L is ordinary text. |
| Z | Toggle ChessBeacon's local engine analysis while the board or an engine control has focus. ChessBeacon maps this key to local analysis because it does not provide Lichess server analysis. |
| Alt+Shift+A / Alt+Shift+D | In Analyze, step through a selected staged line or cycle the active branch's engine candidates. In View and Watch Game, cycle current engine candidates. |
| Escape | Cancel a selected piece first, then leave an engine-line preview, then leave Analyze for the original source position, then use the existing source-board exit behavior. Command input returns focus to the board; native text controls and modal dialogs keep their own Escape behavior. |
| Alt+1 through Alt+8 | Open that engine line rank from a current result, or request the required MultiPV rank and open it when complete. In Analyze, the request targets the current branch node, never the source board. A rank the engine does not return is announced as unavailable. Compatible searches are reused; a result with too few ranks is widened once. In Play, policy-authorized requests open a temporary read-only View preview and restore Play, focus, and any selected move origin when you leave it. A fair-play denial leaves Play unchanged. Ranks above 8 remain available through `selectline N`. |

In **Analyze** mode, square-selected and SAN/UCI moves change only the copied analysis branch. A legal SAN/UCI move typed while viewing an eligible source position automatically enters Analyze after validation; an invalid move leaves View unchanged. Typing a legal move while a candidate preview is open continues from the displayed preview cursor and copies only the inspected prefix. Square activation in spectator View remains inspection and does not create a variation. `Z` toggles automatic analysis for the displayed position; branch changes restart its search, and results are shown in the candidate list. Candidate selection opens a temporary PV; previous/next PV movement and square inspection stay on that temporary board until you return to the prior position. `insertline` explicitly copies the selected engine line into the persistent branch at its captured starting node. In **View**, policy-authorized engine lines can also be explored temporarily without changing source history. `Shift+G` creates an eligible hypothetical branch in View after a current engine result is ready; inside a preview it materializes the inspected prefix and applies one move. In Analyze it appends one move to the active branch. `Shift+A` / `Shift+D` always navigate source history. In Analyze those shortcuts preserve the current branch and switch to the branch for the newly selected position; a boundary attempt does not change mode or cancel work. Online history is View-only; returning to the live position restores Play when the server source confirms it is current. In **Play**, moves go through the owning offline or authenticated online game session, and the submission source rechecks Play mode and position freshness. A loaded PGN remains read-only outside its analysis branch; move-history navigation does not alter the active game. If account policy revokes engine access, in-flight searches and cached engine recommendations are cleared while user-created branch moves remain. Focus changes speak the focused square; board edges, orientation changes, unavailable actions, and policy denials receive explicit feedback.

Automatic engine speech is a saved setting, shown as **Automatic engine announcements** and **Repeat engine announcements** in the Engine analysis section and in the Watch Game engine box: Off, Best move only, Evaluation and best move, or Full line, spoken after every completed analysis or only when the position changes. `V`, `G` and the candidate keys always speak what you asked for, whatever that setting says. For a progressive search, the first available preliminary answer is spoken once; repeated key presses and interim reports do not replay it. The final engine update is announced once automatically: changed answers are spoken, while unchanged answers get a short completion confirmation. A completed cached answer is spoken once when you ask. Moving to another position, replacing the query, or stopping analysis cancels the previous query's speech session.

## Offline game controls

The labeled **Offline chess** buttons do not add board-key shortcuts. They remain separate from command text entry and include:

- **New game…**: choose a freeform analysis board, local players or a UCI opponent; game settings include your color or random, engine strength, optional clock/increment, player names and auto-flip.
- **Game action** changes with the session: **Pause game**, **Resume game**, or **Restart game**. Starting a new game replaces the current game through the existing save/discard confirmation. **Undo turn**, **Resign**, **Claim draw**, and **Retry engine** appear or enable only when the session allows them. Engine-game undo removes the latest complete player/engine turn when possible. Retry appears after an engine failure pauses the game.
- **Save PGN…**: write a game to a user-selected `.pgn` file.
- **Return to game**, **Read status**, **Read clock**, and **Read last move**: inspect or return to the active session. Clock refreshes do not speak every second; short-time warnings are emitted once at configured thresholds.

Use **Continue a game** to resume an unfinished saved offline PGN; the clock starts paused. Use **Review & Analyze** to open an external PGN or a completed locally archived offline game. When replacing a changed game or closing the dialog, choose Save, Discard, or Cancel. File reading and writing run in background workers. The board can be reviewed without replacing the current session.

The New Game dialog gives each choice and text/spin control an accessible name. After starting a game, focus returns to the selected board square.

## Command input

Press **I**, type one command, then press Enter. Pressing Enter clears the command input box after either success or failure (Alt+Up recalls previously accepted commands). Escape clears the box and returns to the selected board square.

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
| `e4`, `Nf3`, `nf3`, `bc4` | In Play, submit a legal SAN move through the game session. In Analyze, edit only the hypothetical branch. In eligible View, a legal typed move enters Analyze and changes only its branch; from an open engine preview it continues from that displayed cursor. Piece letters are accepted in either case; the board resolves lowercase input against legal moves. This includes captures, disambiguation, check/checkmate suffixes, promotions, and `o-o` / `o-o-o` castling. If lowercase text could name more than one legal move, ChessBeacon asks for standard SAN capitalization. |
| `e2e4`, `a7a8n` | Play a legal UCI move; promotion suffixes `q`, `r`, `b`, or `n` are supported. |
| `eval`, `best`, `best N` | In eligible analysis, announce the current engine evaluation / best move. `best 2` reads the second candidate for the current position; N can be 1–128. Asking for a rank beyond the current search's MultiPV searches that position again with enough candidates, without changing the saved MultiPV; if the position simply has fewer legal moves, ChessBeacon says how many are available. |
| `prev`, `next` | Navigate one move backward / forward in PGN or online-game history. |
| `prev line`, `next line` | In Analyze, step backward/forward through the selected staged line; otherwise select the previous / next engine PV variation. |
| `view`, `analyze`, `play` | Switch interaction mode. Analyze creates or resumes a separate branch; View is read-only; Play routes moves through the owning game session. |
| `line 2>1(2)`, `nextline 1(2)` | Search a rank path on successive positions, then search the remaining continuation. With a line preview open, the search starts at the displayed ply instead of the original position. The `m` suffix counts full moves, e.g. `line 1(4m)`. |
| `lines 4(4)` | Explore up to four returned MultiPV candidates, each four moves (eight plies) long, with a separate final-position evaluation per line. Lengths count complete moves; suffix with `p` to count plies instead. |
| `selectline 2`, `readline` | Select an available engine choice, or open the selected line in NVDA's native wx move list (previous moves under one heading, the line under another, with a Copy button). N is validated against the engine lines actually returned, not a fixed four-choice limit. Each list item names the moving color and move number using the selected speech level, for example "2. White knight f3". Selection announces a concise summary only. |
| `branch`, `branch 2`, `redo [N]` | Announce numbered saved alternatives as natural move descriptions, select one, or continue through the preferred branch. N is validated against the children actually available at the current branch position. |
| `parent`, `root`, `undo`, `redo`, `back` | Navigate the analysis tree; `back` restores the saved View position. |
| `help`, `help <topic>`, `help all` | Open command topics, detailed syntax for one topic, or every documented example in the native read-only viewer (Escape returns focus to the command input). Unknown topics speak a brief hint instead. |

Enter submits the command once, clears the command field, and keeps focus there (except `b` / `board`, which returns to the board). Rejected or illegal commands speak a user-requested error message, and `Alt+Up` recalls accepted commands. Escape clears the field and returns to the board. Online moves still wait for server confirmation before changing the board. A server confirmation or rejection leaves any new text you have typed in the field.

## Engine analysis controls

Set the default engine and configure per-engine Threads, Hash and UCI options in **Chess engines**. Set candidate count, time or depth/nodes, PV length, exploration budgets, prefetch and announcement preferences in **Chess engines → Analysis preferences…**. In the **Engine analysis** section, the single stateful analysis button changes between **Analyze current position**, **Stop analysis**, and **Stopping analysis** from the live engine state. Focus it and press **L** to toggle analysis. Speech detail is selected once in **Settings** and applies to moves read throughout ChessBeacon. **Read status** announces the current service state; **Read settings** announces effective limits, exploration budgets, prefetch state and any requested option the engine does not advertise. V, G and candidate requests reuse compatible complete results, answer from eligible preliminary results, or start/join the calculation for the currently displayed position. They always pass current fair-play capability checks. Analysis is allowed on the freeform analysis board, completed-game review, and a paused engine-opponent practice game; it is denied during local human-vs-human games even when paused.

When analysis completes, the dialog announces the candidate count and the first choice, including the moving color. While automatic analysis is enabled, a move or history-position change cancels the old search and starts a new search for the new position. The candidate list contains only lines returned by the engine. Select a candidate to view its temporary position. **Previous engine move**, **Next engine move** and **Return to starting position** appear only while an engine line is open, and each direction is enabled only when that step is available. Use them to step through the line, and focus a square button or press O to inspect the temporary board. Backward/forward line steps report the resulting position, and returning to the start says "Starting position of this engine line." **Escape** with a square focused, **Return to starting position**, or `returnline` restores the original review position and square. If the underlying position changes, the old candidates and PV are rejected. In Analyze mode, `line`, `lines` and `nextline` run staged searches in the separate branch; `selectline` reports the choice, first move and final-position evaluation and says when only part of the line was found, while `readline` opens the native move list window Exploration bounds are 1–4 root candidates, 1–8 rank selectors and 1–20 plies; `selectline` is validated against the engine candidates actually returned. See [branch exploration syntax](branch_exploration_syntax.md).

Engine settings are saved in NVDA's user configuration. The engine executable is external; ChessBeacon does not bundle, download or install it. See [the engine integration guide](engine_integration.md) for setup, score, fair-play and manual-test details.

In **Play Online**, account authentication is managed centrally from **Lichess account** on the main menu (saved credentials restore automatically in the background on startup). Ongoing games and challenges load and synchronize automatically via the shared repositories and account-event stream, while **Refresh** remains available optionally. The page also offers **Browse My Games…** plus direct completed-game import/save by game ID. Draw and resignation controls appear only while an online game is active; Accept draw and Decline draw appear only for an opponent's incoming offer. Accept challenge and Decline challenge bind to a selected incoming challenge, while Cancel challenge binds to a selected outgoing challenge. Square selection works on an active online board; selected moves are submitted to Lichess and the board changes only when the game stream confirms them. Type SAN or UCI in the command field to submit a move online. Network operations run in the background, and an incoming move does not change keyboard focus. Multiple opponent moves arriving together are announced in order using the selected move wording. When reviewing history or analyzing a detached position, live moves do not change the displayed board or interrupt with move feedback. Your active online games, including correspondence games, deny engine assistance. Offline play and Review & Analyze use separate boards. The `c`/`clock`, `l`/`last`, and `o` commands work in the command field; `o` cannot report a rating.

Watch Live and Official broadcasts no longer duplicate account-management button bars; Official broadcasts prompts for contextual OAuth sign-in only when opening protected details/search/PGN features while signed out, and automatically resumes non-mutating browsing operations once verified. Account sign-out remains blocked while a competitive game is active; a failed remote revocation is reported as signed out on this device when local credentials have been cleared.

In **Play Online**, select an entry in **Ongoing games** and press Enter or choose **Open selected game**. To accept a challenge, browse **Pending Lichess challenges** and choose **Accept**. Filter by opponent, rating range, time format (Blitz, Rapid, Classical, correspondence or unlimited), and rated or casual. The browser rechecks the incoming challenge with Lichess before accepting it. For username-free matchmaking, set the initial minutes, increment, rated or casual, color, and optional minimum and maximum opponent rating, then choose **Find a public standard game**. The rating limits default to your current rating for the selected clock's Lichess time category, plus or minus 100. Set both limits to zero to include any rating. The defaults adjust when you change the clock until you edit the limits yourself. The Board API supports public Rapid and Classical searches. Choose **Cancel search** to stop. When Lichess confirms a match, ChessBeacon automatically connects to it and loads its board after the first authoritative position arrives. A match found during cancellation is still opened. If an unrelated game session is already active, it is not replaced. Lichess does not provide a public lobby roster through the Board API. See [the Lichess Blind Mode tutorial](https://lichess.org/page/blind-mode-tutorial) for the reference interaction model.

### Watch Live tournaments and games

Choose **Watch Live** from the main menu. Available cached Arena tournaments appear immediately while refreshing in the background (with **Refresh tournaments** available optionally). Selecting a tournament automatically loads its running (`status=started`) games after a short debounce, or you can activate **Load games**. Choose a game and activate **Watch selected game**. The board workspace remains separate from the ordinary board and the main menu. The selected game uses Lichess's unauthenticated public game stream, which is delayed by three plies while the game is ongoing. Player names, ratings when provided, status, available clock values and the latest server-confirmed position are shown. No moves can be submitted from this workspace.

The watcher offers First position, Previous move, Next move, Latest history and Return to Live controls. **Save available PGN** is enabled only after exportable history has loaded. It requests the game's PGN in the background for history. History is enabled only after the PGN parses and contains the latest server-confirmed position; navigation stops at that confirmed position. If history is unavailable or cannot be reconciled, only confirmed stream positions are shown, and no missing moves are inferred. `Shift+A` / `Shift+D` or `prev` / `next` navigate loaded history. **Home**, `live`, or `return live` returns the board to the latest available spectator position. Home also works from the watcher’s engine controls. Type `readmoves` to open the confirmed game moves in a native, read-only window. Use arrow keys to read, Tab to reach Copy all or Close, and Escape to return to the watcher. Copy all copies numbered SAN. Type `sync` or `status` to hear whether the board follows that position, how many plies behind it a reviewed position is, and whether the stream is synchronized. **End** returns to the latest confirmed PGN position. `C` reports whether the last confirmed move captured a piece even if PGN history is unavailable; `T` and `clock live` read both latest clocks even while reviewing. Use `clock history` to read recorded `%clk` values at the reviewed ply. `clock status` also reads the time control when the PGN provides a recognized format. `Ctrl+F` reads the viewed FEN. Public spectator readings identify the three-ply delay and are not represented as exact running clocks. `V`, `G`, `Alt+Shift+A/D`, and `eval` / `best` analyze the currently viewed public position only when the account-wide fair-play guard permits; engine assistance is disabled while the user is in any active competitive game. `stop` cancels analysis. `view` and `analyze` switch between source inspection and the copied hypothetical branch; in Analyze, `Z` toggles branch analysis and `Shift+G` appends the best move to that branch. Analyze moves never submit to Lichess. While following live in Analyze, new confirmed positions advance the visible branch to the latest source position; previous branches remain available when their positions are revisited. Analyze mode announces every newly confirmed move in order and plays one latest-move cue for a catch-up batch. Authoritative corrections do not produce new-move feedback. An open engine line remains pinned and announces newly confirmed moves with “Live game” and plays their normal cue when sound is enabled in both View and Analyze. Analyze also reports arrivals during explicit history review. If you opened the line while following live, Escape or `returnline` resumes at the newest confirmed position. If you opened it while reviewing history, closing the line returns to the reviewed ply. In View, live following and open engine lines announce every verified move in order, including catch-up batches. When the feed only confirms the new position, a following board announces that position. Returning from Analyze to a previously following View resumes at the latest confirmed move. Repeated or metadata-only updates do not produce move feedback. Board-edge attempts use a boundary cue with spoken fallback. Board flips are spoken, and changed square focus is announced by its accessible name.

Watch Game supports standard chess. The public stream and PGN export can be delayed; “live” means the latest position Lichess has made available, not necessarily the current board on the playing site. Network access is optional; offline boards and PGN review remain available without it.

### Official Lichess broadcasts

Choose **Official broadcasts** from the main menu. Refresh loads Lichess's public official-event index; the **Filter events** field searches that loaded list locally, with event status and sort controls, so discovery does not require sign-in and does not interrupt an already loaded round. Use the separate **Search Lichess** field and activate **Search all broadcasts** for older or non-featured events such as a World Chess Championship edition. Search results are paged using Lichess's returned page links and the submitted search text, even if you edit the field before paging. `Ctrl+F` focuses the current page filter; `Ctrl+R` refreshes or retries; F1 reads browser help. Highlight an event and press Enter or activate **Open selected event** to commit it and load complete round details when the list is only a preview. The Rounds page has text, status and sort controls. The Games page filters by either player and supports status and sort controls. Connect account starts browser authorization when needed. The additional `study:read` scope is used for broadcast search, event and round details, round PGN export, and live PGN updates. Highlight a round and press Enter or activate **Load selected round games**; completed rounds load their PGN without a persistent stream, while live or upcoming rounds open the round stream. Use **Export round PGN** to save a round to a file. The game list updates in the background. Select a game and activate **Watch selected game** (or press Enter on a game list item) to review its read-only board. `Shift+A/D`, `Home`, and `End` navigate its available history and latest update: **Home** (or `live`) returns to the latest confirmed broadcast position, and **End** jumps to the end of available PGN history. The board opens in **View** and follows confirmed moves. Enter **Analyze** to explore a separate branch. If a temporary connection error interrupts the round stream, ChessBeacon tries to reconnect in the background while keeping the last confirmed position available. When the stream ends or retries are exhausted, use **Retry broadcast** in the watcher. No moves can be submitted. Arena games remain in **Watch Live**.

Type a command in **Broadcast command** and press **Enter**. It accepts `events [live|upcoming|completed] [text]`, `player <name> [color white|black]`, `games [unfinished|white won|black won|draw]`, `round <id|name|number|latest>`, `sort recent`, and `open <Lichess URL>`. These commands update the same browser filters or navigation actions as the controls. **Recently watched** reopens a saved game once its round data is available. **Event details** reads longer tournament metadata only when requested.

The **Offline game** controls create a local or engine-opponent game, pause/resume, undo, resign, restart, claim an available draw, save a PGN, and enable analysis after a game ends. Completed played games are saved automatically in the local archive. Open **Review & Analyze** and choose **Review saved offline games…** to review one; use **Analyze completed game** on its finished board to enter Analyze mode. Use **Continue a game** to resume a saved unfinished game. Engine analysis is available after an offline game ends, while active human-vs-human games remain protected. Control availability follows the session's own action state: resign and undo are disabled once they no longer apply, Retry engine appears only after an engine-opponent failure, and Save PGN is enabled only for a played non-analysis game. New Game settings include player color (including random), engine strength, optional time and increment, player names and board auto-flip. A restored game starts paused; offline time does not run while ChessBeacon is closed. After choosing **against engine**, the game starts in Play automatically. Select a piece and destination with Space/Enter, or type SAN/UCI in the command field; both paths submit the human move through the offline game session, and the engine starts its reply automatically. The user does not need to type `play`. The freeform analysis board remains available separately. Online games use Lichess clocks and server-confirmed moves. The Settings activity hides the chessboard and its shortcuts; normal control keys, F1 help and Escape back to the main menu remain available.

See [the shortcut compatibility matrix](lichess_keyboard_compatibility.md) for context-specific support and unsupported Lichess commands, and the [Lichess Blind Mode tutorial](https://lichess.org/page/blind-mode-tutorial) for the reference interaction model.


### Position inspection

From any board square, press **I** to focus **Command input**, type one command, and press **Enter** to execute it. Pressing **Enter** clears the command input box after either success or failure, speaking feedback or opening the native viewer once input/focus settle. Focus stays in the command field except for `b` or `board` (and `b <square>` or `board <square>` where supported), which moves focus to the current or requested board square. Press **Alt+Up** or **Alt+Down** to recall accepted commands from this board session. **Escape** clears the field and returns focus to the board. Type `help`, `help <topic>`, or `help all` (or activate **Command help**) to open the native read-only help viewer (use arrows to read lines, Tab to **Copy all** or **Close**, and Escape to return); unknown topic names speak a brief suggestion.

Command help lists topics available for the current source and policy. For example, it omits real move entry when an online move cannot be submitted and omits engine or hypothetical branch topics when fair-play policy disallows them. `help <topic>` uses the same filtered topic list.

- Open `help inspection` for tasks such as checking a piece's mobility, finding open files, or previewing a move.
- Open `help spatial` for examples that combine commands. Start with `square d5` for occupancy and control, then use `access d5` to find legal moves there.
- Open `help navigation` while reviewing a game or following a live board. It shows how to step through history, return to live, and read the confirmed moves.

Enter these commands in the board command field to inspect the displayed source, analysis branch, or preview. They compute deterministic chess facts directly from the displayed board without mutating it, and they follow the same account fair-play guard as engine analysis (enabled for offline analysis, completed-game review, paused engine-opponent practice, and public spectator/broadcast boards when no active competitive game is in progress; denied in active human games).

| Command | Result |
| --- | --- |
| `value d5` | Conventional material points, legal move count for the side to move, attackers, defenders, and pin status. |
| `threats d5` | Geometric attackers and defenders, legal captures against the piece by the side to move, immediate recaptures, pinned attackers, and pin status. |
| `mobility d5` | Legal move count and list when the piece is on the side to move, plus geometric attacks and pin status. |
| `compare d5 f3` | The same activity summary for both pieces. |
| `pieces` | Piece counts by color and counts of pinned and undefended attacked pieces. |
| `weakpieces` | Potential vulnerabilities based on the attacked and undefended heuristic, excluding kings, with attackers and pin status. |
| `control e4` | Geometric white and black controllers of the square, including pinned controllers, without including pawn pushes. |
| `access e4` | Legal moves to the square for the real side to move (including pawn pushes, promotions, and en passant), restricted geometric attackers, and opponent geometric control. |
| `uncontrolled [white\|black]` | Squares uncontrolled by either side, or uncontrolled by White or Black. Default speech gives the count and rank breakdown. Add `details` to open the native viewer. |
| `files` | Classification of all eight files as open, half-open for white, half-open for black, or closed, with major pieces on open or half-open files. |
| `file e` | Status, pawns, pieces, geometric rook/queen rays, and actual same-file legal rook/queen moves for the side to move. |
| `rank 4` | Occupancy and white/black control along the rank, plus geometric rook/queen rays and same-rank legal rook/queen moves. |
| `diagonal d4` | Square color and each diagonal through the square, showing the first blocker or board edge in each direction from that square, plus diagonal pieces, rays, and same-diagonal legal bishop/queen moves. |
| `whatif Nf3` | Hypothetical deterministic diff on a board copy for any legal SAN or UCI move: check/countercheck resolution, square control gained/lost, defensive and pin state changes, and file/ray changes. |
| `<command> details` | Open any inspection result's full detailed report in the native, read-only viewer (with Copy all and Close; Escape returns focus). |

Geometric attacks include attacks from pinned pieces. Legal moves obey turn, pins, check, and king safety. Conventional material points and the vulnerability heuristic are independent of engine evaluation.

`threats` reports legal captures against the selected piece and any immediate legal recaptures on each capture destination. This includes en passant, where the captured pawn occupies a different square. These are chess-rule facts about one exchange step. Geometric attackers can still be listed when a pin prevents a legal capture.


### Game history and engine moves

On Review & Analyze, Watch Live, and Official Broadcast boards, use the **Previous game move** and **Next game move** buttons to step through moves actually played. Their availability follows the active source's history cursor; first/latest controls disable at the corresponding boundary. In Review & Analyze View, Space/Enter on a side-to-move piece selects it; Space/Enter on a legal destination applies that hypothetical move and enters Analyze automatically. An illegal destination leaves the board in View. Watch Live and Official Broadcast View remain read-only. **Page Up** and **Page Down** step through the current analysis branch when it contains hypothetical moves, or through game history otherwise. For the selected engine preview, use **Ctrl+Page Up** and **Ctrl+Page Down** or the **Previous engine move** and **Next engine move** buttons. The `prev` and `next` commands navigate game history; `prev line` and `next line` navigate engine previews. Engines and history are available when their respective source and analysis permissions allow.

The shared **Settings** page contains one saved **Speech verbosity** choice for all workspaces: **Beginner** says the piece and both squares ("Black knight from g8 to f6"), **Intermediate** says the piece and destination ("Black knight f6"), and **Advanced** says colored SAN ("Black Nf6"). Changes to speech and sound preferences save immediately. Numbered history and move-list entries add the move number and side. Captures, checks, promotions and castling remain identifiable at each level. Existing saved Detailed, Standard and Minimal values map to Beginner, Intermediate and Advanced. In practical order, Settings contains speech, sound controls, offline game defaults, a shortcut to the Chess engines manager, and downloaded-data cache controls when available. Sound controls include theme, volume, custom pack selection and preview, plus optional history, hypothetical, variation, game-result and low-time playback switches. History navigation speaks the crossed move alongside its directional cue; muting history sounds still leaves the speech. F1 opens Settings help; Escape or **Back to main menu** returns to the main menu. Change search limits, exploration budgets, and automatic announcement preferences in **Chess engines → Analysis preferences…**. Review & Analyze retains engine start/stop, status, and line navigation controls. See [board sound architecture](board_sound_architecture.md).

### Spatial analysis

Use these deterministic commands in the command field (**I** from the board).
They inspect the displayed position and use the same authorization as other
position inspection. The commands work without a chess engine. By default,
NVDA speaks the main findings with a short list of useful squares or moves.
Add **brief** for one finding or **full** to read the complete report in the
native viewer. This choice is independent of the global move speech level.
Use `help control`,
`help square`, `help access`, `help region`, `help space` or `help zones`
for command-specific filters and examples. Use `help spatial` for the region catalog.

| Command | Result | Examples |
| --- | --- | --- |
| `control` | Names the controllers of one square or identifies where each side has control. | `control d5`, `control white exclusive empty`, `control balanced center` |
| `square d5` | Leads with the occupant, control, and legal moves to the square. Full reports also give geography and pawn influence. | `square d5 black`, `square d5 brief` |
| `access` | Groups the side to move's legal moves by destination so you can compare which pieces can reach it. | `access knights center`, `access file-c captures`, `access uncontested` |
| `region` | Shows pieces in the area, noteworthy controlled squares, and legal ways into it. | `region quadrants`, `region black-kingside dark full` |
| `space` | Points out where one side controls more squares and quantifies the difference. | `space white black-territory`, `space extended-center` |
| `zones` | Locates the largest matching connected area. Full reports list the other areas and their members. | `zones exclusive`, `zones white dark diagonal full` |

Predefined regions include `board`, `center` (d4, e4, d5, e5),
`extended-center` (c3 through f6), `queenside`, `kingside`, and
`white-territory` / `black-territory`. Each territory has `white-queenside`,
`white-kingside`, `black-queenside`, or `black-kingside` quadrants as applicable.
Use `light`, `dark`, `white-light`, `white-dark`, `black-light`, or `black-dark`
for color complexes. `white-king-zone` and `black-king-zone` reach one square
around the king, and `white-extended-king-zone` and `black-extended-king-zone`
reach two. These regions exclude the king's square. `file-a` through `file-h`
and `rank-1` through `rank-8` identify individual files and ranks. Combining
names selects their intersection, and argument order is flexible.

Geometric control includes pinned pieces. Piece-type filters identify a piece's contribution
without changing how both sides' full control is counted.
`access` uses actual legal moves, and `exclusive` and `uncontested` describe the
destination before the move. Zone connectivity defaults to shared edges
(`orthogonal`), or shared corners (`diagonal`) in single-color complexes. Use
`adjacent` for both.

#### Practical Spatial Analysis examples

Filters can appear in any order. Use one value from each applicable family:

- **Side:** `white`, `black`, or `both`. Without a side filter, reports compare
  both sides. For `access`, a side filter selects which color's legal moves to
  find, but moves are still generated only for the actual side to move. If that
  color is not on move, no legal moves are reported for it.
- **Piece:** `pawns`, `knights`, `bishops`, `rooks`, `queens`, or `king`.
  This filters the contributing pieces for `control` and the moving pieces for
  `access`.
- **Control:** `exclusive`, `contested`, `uncontrolled`, `balanced`, or
  `superior`. With `access`, `exclusive` requires control by the mover's side
  alone. `uncontested` requires no opposing controller and includes squares
  controlled by neither side. Both describe the position before the move.
- **Occupancy:** `empty` or `occupied`. For `control` and `zones`, this filters
  the squares being measured. For `access`, it describes the destination
  before the move. Use `captures` or `quiet` to filter the move itself.
  En passant is a capture to an empty square.
- **Move kind:** `captures` or `quiet`, for `access` only. This uses legal move
  facts, including special moves where they apply.
- **Region:** any predefined region name, or an intersection of names. Regions
  are supported by `control`, `access`, `region`, `space`, and `zones`.
- **Connectivity:** `orthogonal`, `diagonal`, or `adjacent`, for `zones` only.
  These mean shared edges, shared corners, or either kind of contact.

Examples to adapt to the current position:

| Goal | Command | What it asks |
| --- | --- | --- |
| Compare empty squares controlled by one side in the center | `control white exclusive empty center` | Geometric control by White, including pinned attackers; no legal-move or safety claim. |
| Find contested dark squares on the kingside | `control contested kingside dark` | Squares controlled by both sides in the intersection. Add `occupied` or `empty` to narrow occupancy. |
| Inspect one square | `square d5 full` | Occupant, controllers, pawn influence, legal access and region membership in the full report. `square d5 black` focuses side-specific findings. |
| Find legal knight moves into the center | `access knights center` | Destinations reachable by a knight of the side to move. |
| Find captures into an empty intersection | `access captures empty center file-e` | Legal capture moves whose destinations are empty squares in the center/file intersection; this can include en passant, where the captured pawn is not on the destination. |
| Find quiet pawn moves into the opponent king's nearby area | `access pawns quiet black-king-zone` | Legal quiet moves by a pawn of the side to move. Promotions are included when legal; a king zone excludes the king's square. |
| Find legal moves to squares controlled by the mover alone | `access exclusive extended-center` | Destinations under exclusive pre-move geometric control. This is not a tactical-safety test. |
| Compare one side's queenside | `region white queenside` | Occupancy, control, influence and White's occupancy and influence in the selected area. The full report labels legal access with the actual side to move. |
| Compare the four board quadrants | `region quadrants full` | A separate comparison of White/Black queenside and kingside. `quadrants` is used by itself. |
| Measure territory in a file and rank intersection | `space white black-territory file-d rank-6` | White's measurable control and territory in the named intersection; no engine evaluation score. |
| Find empty exclusive-control complexes near a king | `zones white exclusive empty white-king-zone adjacent full` | Connected White-only controlled empty squares around White's king, using either edge or corner adjacency. |

`control <square>` and `control <square> <side>` list the controllers of one
square; square-specific control accepts no other filters. `square <square>`
also accepts only an optional side. For broader control maps, `control` accepts
side, piece, control classification, occupancy and region filters. `zones`
accepts side, control classification, occupancy, region and connectivity.
`region` and `space` accept a side and region intersection. `access` accepts a
square or a region, never both. The parser rejects filters that do not apply to
the chosen command.

Add `brief` to reduce speech to the leading finding, for example
`zones white exclusive center brief`. Add `full` (or `details`) to open a
read-only report with the detailed findings, for example
`access black knights captures center full`. These are output choices, not
filters, and may be placed with the other arguments. Use `help <command>` to
search the concise syntax and examples for one command, `help spatial` for the
region catalog, or `help all` to read the complete command index. In the full
viewer, arrow keys read lines, Tab reaches Copy all or Close, and Escape
returns to the command field.

### Friends and following

Open **Friends and following** from the main menu. The presence filter and name
filter change the visible list without network work. Up/Down moves through
followed players; each row announces the username, title and confirmed presence
(for example "Boris-Trapsky. BOT. Playing a game"). Enter or **View profile**
opens the public profile summary and a read-only details control; Escape closes
the profile before it closes the activity. **Unfollow** changes the relationship
on Lichess. **Watch game** opens the selected player's live public game in the
existing spectator workspace and returns to the same selection when it closes.
**Challenge…** opens Play Online with the direct challenge editor prefilled.
**Find a player** searches after at least four characters and ignores older
responses; Tab reaches the results and the Follow action. F5 refreshes the list
and presence. When an older token lacks the social permissions, **Authorize
Lichess access** requests consent again without signing out.

### Play Online quick pairing and correspondence

Open **Play online** and choose **Find Public Game…**. **Quick pairing** lists the
Lichess presets; choosing one fills the clock and announces it. Rapid and
classical presets run a native Board seek. Bullet and blitz presets explain that
they need the Lichess lobby and move focus to **Open Lichess lobby**, which opens
the official lobby in the browser. Set **Game type** to **Correspondence** to
replace the clock with **Days per move** (1, 2, 3, 5, 7, 10 or 14); a
correspondence seek stays active on Lichess until an opponent accepts and cannot
be cancelled from ChessBeacon. The custom clock, rating range, color and
rated/casual choice are validated before **Start search** sends anything.
