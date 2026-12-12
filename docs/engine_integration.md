# Local engine analysis and opponent play

ChessBeacon can analyze offline positions and completed-game PGN review with an external UCI chess engine. It does not download, install, or bundle an engine. Analysis runs in a worker thread so the NVDA dialog remains available while the engine searches.

View, Analyze and Play are separate interaction modes. Analyze positions live in a copied branch rooted at the selected source position; branch moves never enter PGN history, a spectator session, or a Lichess game. Branch editing and engine recommendations are separate capabilities. A live Play source may switch to read-only View while its session and stream continue. Public spectator positions can be analyzed independently of account activity. A game identified as your own active online game remains restricted. See [analysis modes](analysis_modes.md).

The same configured UCI executable can play the engine-opponent side of an offline game. This uses a separate `play()` request, not analysis variations. The request is tagged with session and position revision; only a legal current response is accepted. If startup/search fails, the game pauses without changing the board, history or result. Retry starts a new request.

## Install and configure Stockfish

1. Open **Chess engines** from the ChessBeacon main menu. Download Stockfish from the [official Stockfish site](https://stockfishchess.org/download/) and use **Add existing engine…**, or use **Download an engine…** to install a supported Stockfish build.
2. Set the default analysis or opponent engine. Use **Configure selected engine…** for per-engine Threads, Hash memory and UCI options, and **Analysis preferences…** for shared search limits, exploration budgets, prefetch and announcement preferences.
3. In **Review & Analyze** or a **Watch Game** window, activate **Analyze current position**. The button becomes **Stop analysis** while work is active and **Stopping analysis** while cancellation completes. Focus the same button and press **L** to toggle it. In Analyze mode, the action applies to the current analysis branch; in View mode, it applies to the viewed position. Both activities provide **Read status**, **Read settings**, and a link to the shared Chess engines manager.

ChessBeacon checks that the selected path points to a file and waits for the UCI engine to initialize. Missing files, unsupported options, startup failures and engine crashes are reported in the dialog and through speech. The process starts only when automatic analysis is enabled or an engine move is requested. On Windows, it starts with `CREATE_NO_WINDOW`, so it does not open a console window.

Any UCI engine supported by python-chess's UCI protocol can be selected. Stockfish is the documented target. Options such as Threads, Hash and MultiPV are used only when the engine advertises them. If MultiPV is unavailable, ChessBeacon reports the single line actually returned. A request above an engine's advertised MultiPV maximum is capped to that maximum.

Engine-opponent strength uses advertised `UCI_LimitStrength` with `UCI_Elo`, or `Skill Level` when that pair is unavailable. If neither is available, ChessBeacon uses a level-specific bounded time search and reports that the engine-specific strength control is unavailable. No engine binary is shipped or downloaded.

## Analysis controls and scores

- Candidate lines defaults to 3 and can be set from 1 to 128; the engine's advertised maximum still applies.
- Set a time in seconds, or set Depth and/or Nodes above zero to use those limits. Depth and node limits replace the time limit for that search: the time value is not sent to the engine, and the readback says so. The ten-minute service safety bound still applies. When both depth and nodes are set, the engine may stop at either.
- Exploration has separate per-calculation and total time budgets; defaults are 10 seconds and 60 seconds. Configure them in **Chess engines → Analysis preferences…**; they do not change ordinary analysis time.
- Threads, Hash MB and advanced UCI options are configurable per engine. Candidate count, time/depth/nodes, PV display length, prefetch and announcement preferences are shared analysis defaults in **Analysis preferences…**.
- **Automatic engine announcements** decides what is spoken unasked: Off (only when you ask), Best move only, Evaluation and best move, or Full line. **Repeat engine announcements** decides when: after every completed analysis, or only when the position changes. These preferences are edited centrally and apply to Review & Analyze, Watch Live and Official Broadcast game viewers.
- Explicit requests — `V`, `G`, the `eval`/`best` commands and selecting a candidate — always speak, whatever the announcement policy says. Automatic errors, cancellations and policy denials are also always announced, because they are not analysed moves.
- Preferences are saved in NVDA's user configuration, outside the add-on installation directory.
- MultiPV ranks alternative first moves from one search. The list contains only engine-provided principal variations; it does not generate substitute moves.
- Centipawn scores are stored from White's perspective and spoken as a White or Black advantage. Mate scores are kept as mate values and are never converted to pawns.
- **Read settings** announces the effective configuration, including which limit applies, the exploration budgets, the prefetch state, and any requested option the current engine does not advertise.

Minimal speech gives the move and score. Standard speech identifies the candidate rank and side advantage. Detailed speech adds depth and the full displayed PV. Live UCI updates are not announced.

## Settings scope and propagation

Engine preferences have one resolution point per operation. Ordinary analysis and automatic analysis use the visible Engine analysis controls; enabling automatic analysis keeps reading those controls, so a changed thread count, hash, time, depth, node limit, MultiPV or verbosity applies to the next search without stopping and restarting analysis. Exploration captures one options snapshot plus its budgets when the job starts and keeps them for every stage. An in-flight search is never reconfigured mid-calculation.

Saved settings are the authority for consumers that have no editor: a newly opened spectator or broadcast workspace resolves the saved snapshot for each analysis request instead of retaining a copy from construction. New offline engine games resolve the selected opponent engine and its per-engine profile; saved games retain that engine installation ID and reuse its profile when it remains registered, otherwise they use the current default opponent engine. Changing analysis settings does not change an engine-opponent game's strength or thinking time: opponent play is governed by the selected difficulty (Beginner to Maximum) and its difficulty-specific search time.

The announcement policy follows the same rule: both board workspaces and both spectator windows read it from the saved snapshot when a result arrives, so a policy changed in any of them takes effect everywhere on the next result, and a dialog whose controls are older than the store cannot write a stale value back.

When an engine is reused after an engine-opponent move, ChessBeacon restores unrestricted strength (`UCI_LimitStrength` off and the advertised Skill Level/Elo defaults) before ordinary analysis. This prevents a reduced-strength game setting from affecting later analysis or its cached results.


## Browse a principal variation

Analysis identity is semantic: source, cursor and FEN identify the target, while a newer snapshot revision alone does not. Clock, player metadata, connection transitions and history availability do not cancel a search when that target remains equivalent. A real following-live move can move automatic analysis to a new confirmed target; a pinned historical position, engine line or hypothetical branch keeps its own root. Corrections that change relevant history invalidate the old target. Policy revocation continues to stop analysis regardless of position identity. See [live board synchronization](live_board_synchronization.md).

Select a candidate in the result list to put the board display into temporary variation mode. **Next PV move** and **Previous PV move** step along that line. Focus a square button or press O to inspect a square in the temporary position. **Return to game position** restores the selected square and original board. The controller's game or PGN board is never changed by PV navigation. While automatic analysis is enabled, moving the actual position cancels the old search and starts a fresh one; results from older positions are discarded. With board focus, V speaks the current evaluation, G speaks the best move, Shift+G plays that move on an eligible writable offline position, and Alt+Shift+A/D cycles returned engine lines. Alt+1 through Alt+8 open that returned rank from the current analysis result; when no result exists yet, the position is searched for that many candidate lines first and the line opens when it arrives, so the shortcuts no longer depend on running `lines` beforehand. If a V/G/Shift+G request arrives before the current search finishes, ChessBeacon performs it when the result arrives. Z toggles ChessBeacon's local engine analysis; it is mapped from Lichess's server-analysis shortcut because this add-on has no server-analysis feature. L also toggles analysis when an engine control has focus, while board-focused L continues to announce the last move. `best N` announces candidate N from the current search. If N is larger than the returned MultiPV lines, ChessBeacon searches that position once more with at least N candidates (the saved MultiPV is not changed, and only one widened search is attempted) and announces the answer when it arrives; when the position really has fewer moves, it says how many candidates exist. The command field also provides `eval`, `best`, `prev line`, and `next line`; `prev` and `next` share history navigation actions.

## Branch exploration

The command input supports bounded ChessBeacon-specific staged MultiPV searches. `line` re-searches each selected rank at the resulting position; `lines` explores up to four engine-returned candidates. Lengths count complete moves, the way players count them: `(4)` means four moves, eight plies, and a `p` suffix counts plies instead (`(4p)`). Both use a separate final-position evaluation, report partial PVs and retain only returned legal moves. See [branch exploration syntax](branch_exploration_syntax.md) for grammar, bounds and score semantics. One shared engine service runs one exploration job at a time; the configurable stage and overall deadlines also apply to depth-limited searches. Existing jobs finish with the budgets captured when they started.

## Analysis job ownership

`AnalysisJobManager` assigns ordinary searches, direct analysis-branch searches and staged exploration a shared job ID and request generation. Each ticket records its workspace, source, source position, authorization context and policy revision. Ordinary and direct-branch callbacks also compare the returned FEN and position ID with the captured request through one pure-Python identity predicate. Starting work in another workspace supersedes the previous pending ticket even when both requests have the same FEN. A canceled or superseded ticket can no longer publish a result; the owning controller or exploration service then separately stops its engine request and releases timers or staged state. This keeps result invalidation immediate while preserving explicit ownership of engine cleanup.

The manager is shared by the main workspace and nested Watch Live or official broadcast viewers, each with its own workspace ID. `ui.workspace_dialog` owns the main workspace dialog and `ui.spectator_dialogs` owns spectator and broadcast dialogs. Source navigation, policy revision changes, workspace close and add-on shutdown invalidate tickets before results can reach controls. Ordinary and branch callbacks are applied on the wx thread, and staged-exploration results are rechecked against the completed ticket, source, workspace and policy before display. Worker-reported success, failure and cancellation have distinct terminal states and diagnostic events; owner cancellation invalidates the ticket before the engine is stopped. The UCI service still owns its single process, serial worker, search timeout and shutdown behavior; the job manager adds no worker queue or second engine process.

## Fair-play boundary

`PolicyService` is the shared authorization authority. It evaluates the source context and capabilities, account-wide competitive-game IDs, correspondence restrictions, position writability and authorization freshness, returning an immutable decision with a stable reason code. A never-connected installation remains usable for offline analysis. A restored protected marker is treated as active and unconfirmed; sign-in, stream reconnect/failure and failed account refresh mark activity unknown until an authoritative `/account/playing` refresh succeeds. Play Online enforces competitive restrictions on its live game and history. Offline play and Review & Analyze use their own boards and remain available when Lichess account activity is unknown or active.

Checks remain at each boundary: application mode/command acceptance, engine execution in `EngineService`, result acceptance in `EngineAnalysisController` and dialog branch callbacks, and real-move submission in the owning offline or online source. A real move requires Play mode, a source that grants `MOVE_SUBMISSION`, a writable current position and fresh source authorization. A change to the source's applicable authorization cancels in-flight engine analysis; when engine access is revoked, cached recommendations are removed from visible lists and analysis branches while the user's branch moves remain. Stale account activity alone does not prevent a move through the active owning session. The live local human-vs-human source does not grant engine recommendations while active, paused or completed; an imported PGN review is a separate post-game review source. Online correspondence games continue to deny engine assistance. Analysis and opponent searches share one serialized UCI process and cannot overlap. The engine service is not connected to the Lichess Board API, and online engine-assisted gameplay is not implemented.

Any future gameplay or MCP surface must use the same capability-checked controller and must not call the engine service with a competitive position. Do not weaken this boundary to expose engine output during active games.

## Licensing and limitations

Stockfish is distributed under GPL-3.0. ChessBeacon does not redistribute its binary. If a future release distributes Stockfish, the distributor must meet the engine's license requirements for the exact binary; consult the [official Stockfish license and distribution notes](https://github.com/official-stockfish/Stockfish#terms-of-use). Other UCI engines may have different licenses and option behavior; check their terms separately. The bundled python-chess library and its license remain part of the add-on.

Automated tests use mocked UCI engines. NVDA/wx focus and speech behavior, a real Stockfish game, real difficulty-option behavior, and process termination on a live NVDA unload still require manual verification.

## Manual NVDA checks

1. Configure Stockfish using only the keyboard; verify labels, tab order, Browse, numeric controls and speech verbosity.
2. Start a timed search and a depth-limited search. Confirm the board remains responsive and speech does not repeat each engine update.
3. Enable automatic analysis, make a move, and navigate a PGN position. Confirm each position starts a fresh search, stale results are ignored, and Stop disables automatic restarts. Then set **Automatic engine announcements** to Off and confirm a completed search is silent until `V`/`G`; set it to Best move only and confirm the evaluation and line are not spoken; set **Repeat engine announcements** to only when the position changes and confirm a re-search of the same position stays silent.
4. Press Z on a board square to toggle local analysis. Press L with an engine control focused to toggle it, then press L on a board square to confirm it still reads the last move. Confirm L and Z in the command edit field remain text.
5. Press V/G/Shift+G while analysis is running and verify each request is fulfilled for the same current position when it completes. Test `best 1`, `best 2`, and a rank above the configured MultiPV; the higher rank must trigger one new search with more candidates and then speak that choice. Confirm Shift+G is blocked on archived PGNs and watched games.
6. Confirm MultiPV candidates and accessible SAN speech. Try an engine without MultiPV if available.
7. Select a candidate, step forward and backward, inspect squares and return. Confirm the PGN/game position and focus are restored.
8. Navigate the PGN or change the offline board during analysis; confirm cancellation and stale-result rejection.
9. Start a local-human game, pause it, and verify engine analysis remains denied. Start a computer game, pause it, and verify practice analysis is allowed.
10. Play a move against the engine. Check the selected difficulty's advertised UCI option or bounded fallback message, legal move application, single announcement and unchanged focus. Restart or undo during a search and confirm stale moves are discarded.
11. Exercise an active-competitive `GameContext` through the controller and verify no engine process starts.
12. Close the dialog and disable/reload the add-on during a search. Confirm the engine process exits and no orphan remains.
13. Activate **Read settings** before and after the engine starts. Confirm it names the effective limit, exploration budgets and prefetch state, and that an engine without Threads/Hash support is described accurately after its first search.
14. Play several moves against a Beginner engine, then start automatic analysis on the same process. Confirm the analysis is no longer strength-limited.
15. With automatic analysis enabled, change threads, analysis time and speech verbosity in the controls, then make a move. Confirm the next search uses the new values and subsequent announcements use the new verbosity without restarting analysis.

The optional **Nodes** setting limits each UCI search by evaluated nodes. Set it to zero to disable it. Depth and node limits replace the analysis time for that search; when both are set, the engine can stop at either limit. Exploration stage deadlines still apply. **Read settings** reports the resolved limit and any inactive prefetch reason; prefetch is only attempted when no depth or node limit is set and the effective search time is at most two seconds.

When you explicitly start automatic analysis, the status field can show one provisional candidate while the same UCI search continues. Only the final ranking populates the candidate list or answers move commands. Automatic searches triggered by later position changes continue to report only their final results, and history navigation with `Shift+A` / `Shift+D` updates the candidate list quietly without speaking engine-analysed moves unless explicitly queried with `V`, `G`, `eval`, or `best`.

For an eviction and process-lifetime workload, run `python scripts/benchmark_exploration_resources.py ENGINE` with `psutil` installed in the development environment. It explores 192 deterministic opening positions with one Stockfish process, revisits recent positions, revisits the oldest entry after eviction, and verifies process shutdown. The JSON report includes cache hits and misses, p50 and p95 delivery times, working-set memory and cumulative engine CPU time. These are host-level measurements, separate from live NVDA responsiveness.

Use `python scripts/benchmark_engine_transitions.py ENGINE` to measure cancellation during real UCI searches. It checks independent cancellation for two callers sharing one search, explicit stop, replacement of the source with a PGN position, a competitive-policy change, and cursor invalidation during ranked exploration. The policy scenario uses an isolated controller and asserts that even a previously cached root is denied. These timers measure service and workspace transitions, separate from screen-reader input or speech latency.


## Multi-engine manager and automatic Stockfish installation

Choose **Chess engines** from the ChessBeacon main menu (before **Settings**) to open the dedicated engine manager (`ChessBeacon — Chess Engines`).

### Downloading Stockfish

1. Open **Chess engines** and activate **Download an engine…**.
2. Select **Stockfish**, choose a stable release version (or activate **Refresh releases**), and review the recommended Windows build, download size, licence (`GPL-3.0-only`), and installation directory.
3. Activate **Download and install**. ChessBeacon streams the archive over HTTPS from official GitHub hosts, verifies the SHA-256 digest when supplied, safely extracts the ZIP archive into an isolated staging directory, validates the UCI handshake (`isready`) and options, and commits the installation into your per-user ChessBeacon data directory (outside the add-on installation folder, so engines persist across add-on updates and NVDA restarts).
4. Downloads run on the application-owned asynchronous runtime and continue if you return to the main menu; you can reopen **Chess engines** to monitor or cancel progress.

### Adding an existing UCI engine

Activate **Add existing engine…** and choose any local UCI `.exe`. ChessBeacon registers it as a manually registered external engine without moving or deleting your file. Removing an external engine removes only its registration and profile.

### Per-engine configuration and defaults

- **Configure selected engine…** opens per-engine resource presets (**Lightweight**, **Balanced**, **Performance**, **Custom**), **Threads** and **Hash** limits, and advanced UCI options dynamically generated from the engine's advertised capabilities.
- **Analysis preferences…** edits the shared search limits, exploration budgets, prefetch behavior, and automatic announcement policy.
- **Set as default analysis engine** and **Set as default opponent engine** can point to different installed engines or versions. Every eligible activity (analysis board, PGN review, Watch Live, Official Broadcasts, and New Offline Game) resolves the active engine and profile from the centralized `EngineSelectionService`.
- **Check for updates** and **Update selected engine** install newer Stockfish versions side by side so you can roll back to an earlier version at any time.
- **Test selected engine** runs a bounded UCI handshake and capability probe (deferred automatically if an active competitive online game is in progress).
