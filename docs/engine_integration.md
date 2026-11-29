# Local engine analysis and opponent play

ChessBeacon can analyze offline positions and completed-game PGN review with an external UCI chess engine. It does not download, install, or bundle an engine. Analysis runs in a worker thread so the NVDA dialog remains available while the engine searches.

View, Analyze and Play are separate interaction modes. Analyze positions live in a copied branch rooted at the selected source position; branch moves never enter PGN history, a spectator session, or a Lichess game. A live Play source may switch to read-only View while its session and stream continue. Analyze is allowed for public spectator positions only when the account-wide competitive-game guard permits engine use. See [analysis modes](analysis_modes.md).

The same configured UCI executable can play the engine-opponent side of an offline game. This uses a separate `play()` request, not analysis variations. The request is tagged with session and position revision; only a legal current response is accepted. If startup/search fails, the game pauses without changing the board, history or result. Retry starts a new request.

## Install and configure Stockfish

1. Download Stockfish from the [official Stockfish site](https://stockfishchess.org/download/) and extract it to a location you control.
2. Open ChessBeacon with **NVDA+Alt+C** and go to the **Engine analysis** section.
3. Activate **Browse…** and select `stockfish.exe`, or type its full path in the executable field.
4. Set the requested Threads and Hash MB, then activate **Analyze current position**. This enables automatic analysis for each eligible position until stopped. Focus an engine control and press **L** to toggle it, or use the labeled controls.

ChessBeacon checks that the selected path points to a file and waits for the UCI engine to initialize. Missing files, unsupported options, startup failures and engine crashes are reported in the dialog and through speech. The process starts only when automatic analysis is enabled or an engine move is requested. On Windows, it starts with `CREATE_NO_WINDOW`, so it does not open a console window.

Any UCI engine supported by python-chess's UCI protocol can be selected. Stockfish is the documented target. Options such as Threads, Hash and MultiPV are used only when the engine advertises them. If MultiPV is unavailable, ChessBeacon reports the single line actually returned. A request above an engine's advertised MultiPV maximum is capped to that maximum.

Engine-opponent strength uses advertised `UCI_LimitStrength` with `UCI_Elo`, or `Skill Level` when that pair is unavailable. If neither is available, ChessBeacon uses a level-specific bounded time search and reports that the engine-specific strength control is unavailable. No engine binary is shipped or downloaded.

## Analysis controls and scores

- Candidate lines defaults to 3 and can be set from 1 to 128; the engine's advertised maximum still applies.
- Set a time in seconds, or set Depth above zero to use a depth limit. Searches also have a hard ten-minute safety bound.
- Threads, Hash MB, PV display length and speech verbosity are configurable.
- Preferences are saved in NVDA's user configuration, outside the add-on installation directory.
- MultiPV ranks alternative first moves from one search. The list contains only engine-provided principal variations; it does not generate substitute moves.
- Centipawn scores are stored from White's perspective and spoken as a White or Black advantage. Mate scores are kept as mate values and are never converted to pawns.

Minimal speech gives the move and score. Standard speech identifies the candidate rank and side advantage. Detailed speech adds depth and the full displayed PV. Live UCI updates are not announced.

## Browse a principal variation

Select a candidate in the result list to put the board display into temporary variation mode. **Next PV move** and **Previous PV move** step along that line. Focus a square button or press O to inspect a square in the temporary position. **Return to game position** restores the selected square and original board. The controller's game or PGN board is never changed by PV navigation. While automatic analysis is enabled, moving the actual position cancels the old search and starts a fresh one; results from older positions are discarded. With board focus, V speaks the current evaluation, G speaks the best move, Shift+G plays that move on an eligible writable offline position, and Alt+Shift+A/D cycles returned engine lines. If a V/G/Shift+G request arrives before the current search finishes, ChessBeacon performs it when the result arrives. Z toggles ChessBeacon's local engine analysis; it is mapped from Lichess's server-analysis shortcut because this add-on has no server-analysis feature. L also toggles analysis when an engine control has focus, while board-focused L continues to announce the last move. `best N` announces candidate N from the current search, with N limited to the returned MultiPV lines. The command field also provides `eval`, `best`, `prev line`, and `next line`; `prev` and `next` share history navigation actions.

## Branch exploration

The command input supports bounded ChessBeacon-specific staged MultiPV searches. `line` re-searches each selected rank at the resulting position; `lines` explores up to four engine-returned candidates. Both use a separate final-position evaluation, report partial PVs and retain only returned legal moves. See [branch exploration syntax](branch_exploration_syntax.md) for grammar, bounds and score semantics. One shared engine service runs one exploration job at a time; stage and overall deadlines also apply to depth-limited searches.

## Fair-play boundary

Before a search starts, both `EngineAnalysisController` and `EngineService` require an explicit fair-play authorization guard. The policy allows the freeform offline analysis board, training, completed-game review, paused engine-opponent practice, and read-only spectator positions only when the account-wide guard confirms no active competitive game. It denies local human-vs-human games even while paused and active competitive games (including correspondence); future context values are denied by default. The account-level controller tracks multiple active games, and a protected marker keeps recommendations disabled across dialog restart until authoritative Lichess account state confirms no active game. The worker rechecks authorization before engine startup and before searching. Context or position changes cancel and invalidate searches. Analysis and opponent searches share one serialized UCI process and cannot overlap. The engine service is not connected to the Lichess Board API, and online engine-assisted gameplay is not implemented.

Any future gameplay or MCP surface must use the same capability-checked controller and must not call the engine service with a competitive position. Do not weaken this boundary to expose engine output during active games.

## Licensing and limitations

Stockfish is distributed under GPL-3.0. ChessBeacon does not redistribute its binary. If a future release distributes Stockfish, the distributor must meet the engine's license requirements for the exact binary; consult the [official Stockfish license and distribution notes](https://github.com/official-stockfish/Stockfish#terms-of-use). Other UCI engines may have different licenses and option behavior; check their terms separately. The bundled python-chess library and its license remain part of the add-on.

Automated tests use mocked UCI engines. NVDA/wx focus and speech behavior, a real Stockfish game, real difficulty-option behavior, and process termination on a live NVDA unload still require manual verification.

## Manual NVDA checks

1. Configure Stockfish using only the keyboard; verify labels, tab order, Browse, numeric controls and speech verbosity.
2. Start a timed search and a depth-limited search. Confirm the board remains responsive and speech does not repeat each engine update.
3. Enable automatic analysis, make a move, and navigate a PGN position. Confirm each position starts a fresh search, stale results are ignored, and Stop disables automatic restarts.
4. Press Z on a board square to toggle local analysis. Press L with an engine control focused to toggle it, then press L on a board square to confirm it still reads the last move. Confirm L and Z in the command edit field remain text.
5. Press V/G/Shift+G while analysis is running and verify each request is fulfilled for the same current position when it completes. Test `best 1`, `best 2`, and a rank above returned MultiPV; confirm Shift+G is blocked on archived PGNs and watched games.
6. Confirm MultiPV candidates and accessible SAN speech. Try an engine without MultiPV if available.
7. Select a candidate, step forward and backward, inspect squares and return. Confirm the PGN/game position and focus are restored.
8. Navigate the PGN or change the offline board during analysis; confirm cancellation and stale-result rejection.
9. Start a local-human game, pause it, and verify engine analysis remains denied. Start a computer game, pause it, and verify practice analysis is allowed.
10. Play a move against the engine. Check the selected difficulty's advertised UCI option or bounded fallback message, legal move application, single announcement and unchanged focus. Restart or undo during a search and confirm stale moves are discarded.
11. Exercise an active-competitive `GameContext` through the controller and verify no engine process starts.
12. Close the dialog and disable/reload the add-on during a search. Confirm the engine process exits and no orphan remains.
