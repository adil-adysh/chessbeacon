# Lichess Blind Mode keyboard compatibility

This matrix compares ChessBeacon with the official [Blind Mode tutorial](https://lichess.org/page/blind-mode-tutorial), [changelog](https://lichess.org/page/blind-mode-changelog), and [legacy guide](https://lichess.org/page/blind-mode-guide). The tutorial was updated June 6, 2026; the changelog was updated April 29, 2026. The legacy guide points readers to the tutorial. The tutorial covers several separate Lichess interfaces, so the same key can have different meanings by focus and mode.

ChessBeacon has one native 8×8 board and a separate command input. Keyboard board gestures are handled only while a square button has focus. Other wx controls retain their normal behavior. The command field has its own parser. This focus boundary prevents single-letter chess shortcuts from stealing text or unrelated control input.

## Board focus: gameplay and review

| Lichess key or command | Lichess context | ChessBeacon behavior | Desired behavior and limitation | Status | Regression test |
|---|---|---|---|---|---|
| Arrow keys | Board focus, all board modes | Move one square in displayed spatial direction; stop at edges | Same, with orientation-aware movement | Implemented | `test_keyboard.py` |
| Space | Board focus | Select a movable piece or complete a legal move | Same; ordinary focus does not announce a piece as selected | Implemented | `test_keyboard.py`, `test_controller.py` |
| Enter | Board focus | Same square activation as Space | Supported consistently as a native-button activation | Implemented | `test_keyboard.py` |
| I | Board focus | Focus command input | Same, then Escape restores board focus | Implemented | `test_keyboard.py` |
| O | Board focus | Announce focused square and occupant | Same; this differs from typed `o`, which reports opponent information | Implemented | `test_keyboard.py` |
| C | Board focus | Announce piece captured by the last move | Same; concise if there was no capture | Implemented | `test_keyboard.py`, `test_lichess_online_session.py` |
| L | Board focus | Announce the last move | Same, using the preserved authoritative online move stack | Implemented | `test_keyboard.py`, `test_lichess_online_session.py` |
| T | Board focus | Read available online clocks | Same; no clock is fabricated when unavailable | Implemented | `test_keyboard.py` |
| M / Shift+M | Board focus, after selecting a piece | Announce legal moves / legal captures | Same, from the selected origin or focused square per ChessBeacon's move-list behavior | Implemented | `test_keyboard.py` |
| F | Board focus | Flip orientation while preserving the logical square | Same | Implemented | `test_keyboard.py` |
| K, Q, R, B, N, P; Shift+piece | Board focus | Cycle to next matching piece / cycle backward | Same; follow displayed board order | Implemented | `test_keyboard.py` |
| 1–8; Shift+1–8 | Board focus | Jump to rank / file while preserving the other coordinate | Same | Implemented | `test_keyboard.py` |
| Shift+A / Shift+D | Board focus | Previous / next PGN or online-history move | Same; online history uses a review cursor separate from the live server position | Implemented | `test_keyboard.py`, `test_lichess_online_session.py` |
| X / Shift+X | Board focus | Scan diagonal rays / reverse diagonal-ray order | Same clockwise order; repeated command advances the ray | Implemented | `test_keyboard.py` |
| Alt+X / Alt+Shift+X | Board focus | Scan rank/file rays / reverse order | Same clockwise order; repeated command advances the ray | Implemented | `test_keyboard.py` |
| `b` / `board`; optional square | Typed command field | Focus the current square or the specified square | Same; input retains its own current focus-restoration behavior | Implemented | `test_commands.py` |
| `p [piece]`, `p A/a` | Typed command field | List matching color's pieces or all pieces | Same; case selects color | Implemented | `test_commands.py` |
| `s [rank/file]` | Typed command field | Read pieces on a rank or file | Same | Implemented | `test_commands.py` |
| SAN / UCI move, including promotion | Typed command field | Apply local move or submit online when at the live position | Same; archived PGN and historical online positions are read-only | Implemented | `test_commands.py`, `test_controller.py`, online-session tests |
| `c`, `clock` | Typed command field | Read available online clocks | Lichess also supports this typed command; ChessBeacon has no offline clock | Implemented | `test_commands.py` |
| `l`, `last` | Typed command field | Announce last move | Same | Implemented | `test_commands.py` |
| `o` | Typed command field | Announce opponent name; state that rating is unavailable | Lichess also announces rating, but ChessBeacon's active-game data does not include it | Partial | `test_commands.py` |
| `abort`, `takeback` | Typed command field | Not accepted | Not implemented: ChessBeacon has no abort-before-start or takeback workflow | Unsupported | `test_commands.py` rejects unknown commands |
| `draw`, `resign` | Typed command field | Not accepted; separate accessible controls exist | Keep explicit UI action and resignation confirmation; no typed remote action | Unsupported | No parser route by design |

## Engine analysis focus and commands

## Public spectator workspace

Watch Live opens from the main menu and lists active Arena tournaments and their games that have status `started`. Selecting a game opens a separate, read-only board on the public game stream, which is delayed by three plies. Board focus gestures inspect or navigate the displayed position; Space/Enter only focus the square button and never submit chess moves. The command field accepts `view`, `analyze`, `line`, `lines`, `nextline`, `selectline`, `readline`, branch-tree commands, `prev`, `next`, `live`, `eval`, `best`, `prev line`, `next line`, and `stop`. SAN/UCI input in View is rejected; in Analyze it changes only the copied branch. No command submits a move to the spectator game. PGN history navigation is available only after a validated export; otherwise previous/next history reports that it is unavailable. **Home** or `live` returns to the latest available stream position; **End** returns to the latest confirmed position in the exported PGN. Engine analysis and temporary branch exploration are disabled whenever the user's own account has an active competitive game.

These controls are local workspace behavior, not Lichess page shortcuts. The stream may lag the playing site; “live” refers to Lichess's latest available spectator event.

## Engine analysis focus and commands

The `view`, `analyze`, `play`, `line`, `lines`, `nextline`, `selectline`, `readline`, `branch`, `parent`, `root`, `back`, `undo` and `redo` commands are ChessBeacon-specific extensions. They are not Lichess keyboard shortcuts. `line` and `lines` use bounded local staged MultiPV analysis; they do not invoke Lichess server analysis. See [branch exploration syntax](branch_exploration_syntax.md).

These commands require an eligible offline analysis, training, completed-game review or guarded spectator context and a current engine result. Controller and engine service capability checks remain authoritative. Active competitive account games deny engine recommendations even when another board is displayed.

| Lichess key or command | Lichess context | ChessBeacon behavior | Desired behavior and limitation | Status | Regression test |
|---|---|---|---|---|---|
| V | Analysis board focus | Speak current engine evaluation, including mate scores | Same when the result is current; concise unavailable message otherwise | Implemented | `test_keyboard.py`, `test_engine_presentation.py` |
| G | Analysis board focus | Speak engine-provided best move without playing it | Same; no move is fabricated | Implemented | `test_keyboard.py`, engine presentation tests |
| Shift+G | Analysis board focus | Play best move on offline analysis board or step into the selected PV | Never mutates archived PGN or active online play; an explicit analysis branch is required for archived games | Implemented with documented limit | `test_keyboard.py`, `test_controller.py` |
| Shift+A / Shift+D | Analysis board focus | Navigate previous / next move history | Same; does not move live online position | Implemented | `test_lichess_online_session.py` |
| Alt+Shift+A / Alt+Shift+D | Analysis board focus | Select previous / next engine PV | Cycles only engine-returned lines and preserves source position | Implemented | `test_keyboard.py` |
| `eval`, `best` | Analysis command field | Speak current score / best move | Same current-result and capability checks as V and G | Implemented | `test_commands.py` |
| `prev`, `next` | Analysis command field | Move through history | Same action as board history gestures | Implemented | `test_commands.py` |
| `prev line`, `next line` | Analysis command field | Cycle engine variations | Same action as Alt+Shift+A/D | Implemented | `test_commands.py` |

## Analysis focus outside the board

The Lichess tutorial documents additional Focus Mode shortcuts while focus is outside its board: arrows navigate move history, Space plays the best move, C announces evaluation, X shows threats, L toggles local evaluation, and Z toggles server analysis. ChessBeacon does not capture these keys outside its board. Native wx controls keep their standard keyboard behavior. The engine panel already provides explicit Analyze and Stop controls, but ChessBeacon has no threat-announcement or server-analysis feature; X, L, and Z are therefore not emulated. Space is not rebound outside the board.

## Puzzle and learning commands

The tutorial documents puzzle-only `V` to view the solution and interactive “Learn from Your Mistakes” controls. ChessBeacon has no puzzle or learning mode. These commands are not routed to engine analysis or any substitute feature.

## Focus and safety notes

- Board shortcuts are ignored when focus is outside a square button or is in the command field. Ctrl+O and Ctrl+F are likewise board-only gestures.
- The command field supports existing ChessBeacon board commands plus the listed game-information and engine-analysis commands. Parsing does not grant permissions; the controller and engine service perform context checks.
- `Shift+G` applies one best move to an eligible hypothetical branch from View or Analyze. It does not alter archived source history; Play moves route through their owning game session under policy checks.
- Participant-game history is reconstructed from its authoritative UCI sequence. Watch Game history comes from validated PGN clipped to a FEN confirmed by the public stream; if it cannot be reconciled, no earlier positions are inferred. Reviewing history leaves the latest confirmed state intact, and Watch Game never submits moves.
- This is keyboard-command compatibility, not a claim of feature parity with Lichess. Challenge setup, tournaments, puzzles, broadcasts, server analysis, takebacks, and computer-opponent play are not all implemented in ChessBeacon.
