# Local engine analysis

ChessBeacon can analyze offline positions and completed-game PGN review with an external UCI chess engine. It does not download, install, or bundle an engine. Analysis runs in a worker thread so the NVDA dialog remains available while the engine searches.

## Install and configure Stockfish

1. Download Stockfish from the [official Stockfish site](https://stockfishchess.org/download/) and extract it to a location you control.
2. Open ChessBeacon with **NVDA+Alt+C** and go to the **Engine analysis** section.
3. Activate **Browse…** and select `stockfish.exe`, or type its full path in the executable field.
4. Set the requested Threads and Hash MB, then activate **Analyze current position**.

ChessBeacon checks that the selected path points to a file and waits for the UCI engine to initialize. Missing files, unsupported options, startup failures and engine crashes are reported in the dialog and through speech. The process starts only when analysis is requested.

Any UCI engine supported by python-chess's UCI protocol can be selected. Stockfish is the documented target. Options such as Threads, Hash and MultiPV are used only when the engine advertises them. If MultiPV is unavailable, ChessBeacon reports the single line actually returned. A request above an engine's advertised MultiPV maximum is capped to that maximum.

## Analysis controls and scores

- Candidate lines defaults to 3 and can be set from 1 to 128; the engine's advertised maximum still applies.
- Set a time in seconds, or set Depth above zero to use a depth limit. Searches also have a hard ten-minute safety bound.
- Threads, Hash MB, PV display length and speech verbosity are configurable.
- Preferences are saved in NVDA's user configuration, outside the add-on installation directory.
- MultiPV ranks alternative first moves from one search. The list contains only engine-provided principal variations; it does not generate substitute moves.
- Centipawn scores are stored from White's perspective and spoken as a White or Black advantage. Mate scores are kept as mate values and are never converted to pawns.

Minimal speech gives the move and score. Standard speech identifies the candidate rank and side advantage. Detailed speech adds depth and the full displayed PV. Live UCI updates are not announced.

## Browse a principal variation

Select a candidate in the result list to put the board display into temporary variation mode. **Next PV move** and **Previous PV move** step along that line. Focus a square button or press O to inspect a square in the temporary position. **Return to game position** restores the selected square and original board. The controller's game or PGN board is never changed by PV navigation. Moving the actual position cancels the active search and invalidates its results. With board focus, V speaks a current evaluation, G speaks the best move, Shift+G plays that move on the offline analysis board, and Alt+Shift+A/D cycles returned engine lines. The command field provides matching `eval`, `best`, `prev line`, and `next line` actions. `prev` and `next` share history navigation actions.

## Fair-play boundary

Before a search starts, both `EngineAnalysisController` and `EngineService` require an explicit fair-play authorization guard. The policy allows offline analysis, training, explicit local-engine contexts and completed-game review. It denies active competitive games and correspondence play. Live spectator positions and unrecognized future contexts are denied by default for engine recommendations. The account-level controller tracks multiple active games, and a protected marker keeps recommendations disabled across dialog restart until an authoritative Lichess account refresh confirms no active game. The worker rechecks authorization before engine startup and before searching. Context or position changes cancel and invalidate searches. The engine service is not connected to the Lichess Board API. ChessBeacon does not currently implement an offline engine-opponent workflow; `LOCAL_ENGINE_GAME` is a policy context for a permitted local-game surface, not evidence that such a mode exists today.

Any future gameplay or MCP surface must use the same capability-checked controller and must not call the engine service with a competitive position. Do not weaken this boundary to expose engine output during active games.

## Licensing and limitations

Stockfish is distributed under GPL-3.0. ChessBeacon does not redistribute its binary. If a future release distributes Stockfish, the distributor must meet the engine's license requirements for the exact binary; consult the [official Stockfish license and distribution notes](https://github.com/official-stockfish/Stockfish#terms-of-use). Other UCI engines may have different licenses and option behavior; check their terms separately. The bundled python-chess library and its license remain part of the add-on.

The service has only been exercised with mocked UCI engines in automated tests. NVDA/wx focus and speech behavior, a real Stockfish binary, and process termination on a live NVDA unload still require manual verification.

## Manual NVDA checks

1. Configure Stockfish using only the keyboard; verify labels, tab order, Browse, numeric controls and speech verbosity.
2. Start a timed search and a depth-limited search. Confirm the board remains responsive and speech does not repeat each engine update.
3. Stop a search and verify the engine stops promptly. Start another search and ensure no earlier result is announced.
4. Confirm MultiPV candidates and accessible SAN speech. Try an engine without MultiPV if available.
5. Select a candidate, step forward and backward, inspect squares and return. Confirm the PGN/game position and focus are restored.
6. Navigate the PGN or change the offline board during analysis; confirm cancellation and stale-result rejection.
7. Exercise an active-competitive `GameContext` through the controller and verify no engine process starts.
8. Close the dialog and disable/reload the add-on during a search. Confirm the engine process exits and no orphan remains.
