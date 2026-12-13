# Branch exploration commands

These are ChessBeacon-specific commands, not Lichess website shortcuts or server-analysis commands. Enter them in the board command field after focusing a square and pressing **I**.

| Command | Meaning |
| --- | --- |
| `line 1(2)` | At the current View source or Analyze-branch position, follow rank 1 for two moves (four plies), searching again at each explicit rank step. |
| `line 2>1(2)` | Select rank 2 at the current position, then rank 1 at the resulting position; continue with the best available PV for the rest of the two moves. |
| `line 2>1>2(3)` | Re-search each selector at its own current position, then continue for three moves in total. |
| `line 1(4p)` | Request exactly four plies (two moves) when you want a half-move boundary. |
| `lines 4(4)` | Retain up to four engine-returned root candidates, each with a four-move (eight-ply) PV. |
| `nextline 2>1(2)` | Continue from the displayed preview ply. The result retains the followed prefix so you can replay it from the original board. |
| `selectline` or `selectline 2` | Open the currently selected line or choose engine rank 2. Both begin at ply zero. |
| `readline` | Open the selected line in NVDA's browseable move list: the moves already played under **Previous moves** and the line under **Current line**. Every item names the moving color in words, for example "1. White pawn to e4". A line that starts at the first move is listed once, under a single heading. |
| `readline details` | Read the advanced report: each ranked decision, its evaluation, whether the search was reused and the score. Normal announcements never use this engine terminology. |
| `prev line`, `next line` | Step backward or forward through the selected temporary line. |
| `returnline` | Leave the preview and return focus to the square where you started. The lines remain available. |
| `insertline` | In Analyze mode, explicitly insert the selected line into the persistent branch at the position where it was explored. |

## Continue from the position you are viewing

`line`, `lines` and `nextline` share one rule: they search from the position currently displayed. Open a preview with `line 1(4)`, step into it with **Alt+Shift+D** until you reach the sixth ply, then enter `line 1>2(2)`. Ranks 1 and 2 are chosen from the position at ply six, and the two new moves extend from there. The finished line still reads from where the preview began, so `readline`, `insertline` and source navigation are unaffected. ChessBeacon announces "Continuing from move 6 of the current line" so the search root is never a surprise.

At ply zero, or with no preview open, the same commands start from the branch or source position as before. To search the original position again, use `returnline` (or Escape) first, then run the command.

## The move list window

`readline` opens an NVDA browseable message instead of speaking the whole line. Use browse mode to move by heading or list item:

- **Previous moves** (`h1`) lists the moves already played up to the position where the line starts, one half-move per list item, numbered from the game's own move numbers and reading as "2. White knight to f3".
- **Current line** (`h2`) lists the selected engine line, continuing that numbering.
- When the line starts at the first move there is no previous-move section, so the line is listed once under a single `h1` heading.
- In Analyze mode the branch's own move path is the previous-move section.

**Copy** (or Ctrl+Shift+C) copies the whole move list to the clipboard, and **Close** or Escape returns to the board. The window is offered only on NVDA versions that support these buttons; older versions still open the document. `readline details` keeps its spoken report.

## Explore from the board

1. Enter a command such as `lines 4(4)` and wait for the completion announcement. **Alt+1** through **Alt+8** also work without this step. They reuse a current result when it contains the requested rank, widen a too-small candidate search, or start the required search. In Analyze, the search is for the current branch node. If the engine returns fewer lines than requested, ChessBeacon announces that rank as unavailable.
2. On the board, press **Alt+1** through **Alt+8** to choose a returned rank, use `selectline N` for higher ranks, or press **Alt+Shift+D** to advance into the selected line.
3. Press **Alt+Shift+D** for the next move or **Alt+Shift+A** for the previous move. ChessBeacon announces the move and its color, for example "White knight from c3 to b1, check", plus your place in the line. It does not narrate the action itself: no "undo", "applied" or "back one move" wording. Arrow keys still browse squares.
4. Press **Escape** with a square focused to return to the position and square where you opened the preview. **Return to starting position** and `returnline` do the same. Reopen a rank to compare it from the beginning.

In Analyze mode, use `insertline` when you want to add a selected continuation to your hypothetical branch. Its confirmation names the inserted move with its color ("Inserted the line: White knight to f3"); the branch commands `parent`, `root`, `undo` and `redo` likewise announce the move they move over rather than raw SAN.

Spaces around selectors and parentheses are accepted. Ranks are integers 1–4 separated by `>`.

## Bounds and result semantics

- A rank path has 1–8 selectors, and requested length cannot be shorter than the selector count.
- A length counts complete moves, the way players count them: `(4)` is four moves, eight plies. The `p` suffix counts plies instead (`(4p)` is four plies), and `m` is still accepted as an explicit move. A request is 1–20 plies (up to ten moves); values above 20 are rejected.
- `lines` accepts 1–4 candidates. An engine that returns fewer candidates reports the actual available count and a partial result; ChessBeacon does not invent or substitute a move.
- Every returned UCI move is checked for legality and SAN consistency with bundled python-chess. Illegal or malformed engine PVs are rejected.
- `line` ranks are selected from a fresh MultiPV search at the position reached by the previous selector. After the last selector, ChessBeacon uses its PV if it covers the requested continuation. A shorter PV can require a separate continuation search. Checkmate and other terminal positions end a line early.
- Every nonterminal candidate receives a separate search at its exact final FEN. Scores use the engine's White-oriented centipawn or mate score; the root candidate score is not reused as the final-position score.
- A short PV is returned as partial with its actual final FEN. Engine depth, requested settings and elapsed time are carried with the line result.
- Exploration uses one shared engine service, at most one active job, and configurable per-stage and overall budgets (defaults: 10 seconds per stage and 60 seconds overall). Depth-limited searches are stopped at these deadlines too. A job keeps the budgets captured when it started.
- Capability and source-position checks run before each stage and before delivery. `stop`, switching modes, changing the analysis branch or closing the workspace cancels pending work.

The temporary line viewer and persistent analysis tree have separate cursors. In View, candidate browsing never changes a branch or source history. In Analyze, browsing still leaves the branch unchanged; `insertline` copies the selected line only after validating every move. Existing equivalent child moves are reused and sibling variations are preserved. None of these operations submits a move to Lichess. For modes and fair-play rules, see [analysis modes](analysis_modes.md) and [engine integration](engine_integration.md).

The engine process can reuse up to 128 completed exploration searches in memory. Entries require matching engine settings, position and known variation history. Cache hits pass the same authorization and position checks as fresh results. Replacing or shutting down the engine clears the cache.

The **Prefetch one likely reply after exploration** setting is off by default. When enabled, time-limited searches of at most two seconds can warm one likely reply after a completed command. A foreground request can stop that work. The speculative search uses the same live position and fair-play checks and publishes results only into the authorized cache path.

Compatible in-flight searches can share the engine computation. Each caller receives a result tagged with its own request identity and can cancel independently. The service limits each search to 32 waiting callers.

For an end-to-end command smoke test, set `CHESSBEACON_UCI_ENGINE` to an installed Stockfish executable and run `python -m pytest -q tests/unit/test_board_workspace.py -k documented_rank_commands`. This sends the seven ranked examples through command parsing and workspace dispatch, validates the returned ranks and legal continuations, and checks that line preview leaves the source position intact.
