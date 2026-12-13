# Live board synchronization

## Position identity and updates

`PositionRef` separates a source identity from a cursor identity and a transport revision. `same_analysis_target()` compares source and cursor identity plus FEN; revision changes alone do not mean the analyzed position changed. Online cursor IDs include the confirmed UCI history prefix, so a correction to history at a repeated FEN remains distinguishable.

`classify_game_update()` describes monotonic snapshot changes as semantic categories: new confirmed moves, clock or metadata changes, history availability, authoritative corrections, connection transitions, results, source replacement, duplicates and stale snapshots. Categories can coexist. It never derives intermediate moves from FEN.

`ChessController.apply_online_snapshot()` accepts revisions monotonically and validates the complete authoritative move list against the server FEN. For an unchanged move list and starting position, it reuses the cached board history and returns without notifying position listeners. A new move or corrected history rebuilds the validated history. The online dialog refreshes game controls and clocks for accepted snapshots but only rerenders the 64-square board when the FEN or UCI history changes.

The public spectator cursor owns two views: the newest confirmed source and the user's displayed history cursor. It accepts only newer snapshots, appends live progress while retaining a pinned cursor, and emits a displayed-position notification only when that selected position changes. Explicit history navigation is separate from source advancement. Analysis overrides survive ordinary live progress and clear on explicit navigation or a correction that affects the analyzed root.

## Analysis and following behavior

Following-live view mode advances with confirmed moves. Returning from Analyze restores live following if View was following before the mode change. A continuously following automatic analysis receives a new target when the live board moves; its prior result is invalidated and a new search may start under the existing capability policy. Clock, connection, rating, title, duplicate and revision-only changes do not notify the analysis controller. It also compares the active `(source, position, FEN)` target before cancelling, protecting against redundant callbacks.

Historical review, temporary engine lines and hypothetical branches remain independent of the newest live cursor. Incoming snapshots update their source history but do not relocate those displays. Explicit history review ends with Home or Return to Live. Authoritative history correction changes cursor identity and invalidates an affected target.

Opening an engine line temporarily pins the display while the source continues receiving moves. In both View and Analyze, ChessBeacon identifies newly confirmed moves with a “Live game” announcement so they are distinct from steps through the line. When sound is enabled, the usual move cue plays alongside the announcement. Catch-up batches announce every verified move in order. The sound cue represents the latest move. Escape or `returnline` closes the preview and reveals the newest confirmed position when the user was following live. In Analyze, it resumes the branch for that position and retains the previous branch. If the user opened the line from explicit history review, closing it returns to the reviewed position.

`presentation.spectator_live` owns the shared speech and sound policy for the live board, plain history, Analyze, and engine previews. Both feeds validate their own moves and pass the viewer state to that policy. The viewer state controls feedback independently of how far the game has advanced.

History navigation always pins the viewer, including on the newest available move and when End jumps to the latest confirmed PGN position. Home or Return to Live explicitly resumes following. Use `clock history` for recorded clocks at the reviewed ply. The clock label ticks at the latest confirmed position and shows recorded clocks on older plies. A pinned viewer therefore does not chase later moves; the footer reports how many plies behind live it is.

Official broadcasts use the round PGN stream for routine moves. If the periodic clock refresh reports a position at a later ply, the round session requests one PGN export in the background and applies only a game that extends the currently confirmed move history. A stale or divergent export cannot replace that history, and the round-detail FEN never supplies missing moves. The recovered snapshot goes through the same cursor and feedback rules as a streamed snapshot.

A watched broadcast also converges without relying on every pushed snapshot arriving. Broadcast moves reach the dialog as pushed session snapshots; the dialog timer additionally compares the round session's authoritative game with the displayed one and applies it when it is newer, so a lost or rejected push cannot leave the board frozen. When the session's snapshot cannot extend the local history (for example a server-side correction that has not been classified yet), the stream's position is adopted and the catch-up is announced instead of the update being dropped silently.

## Rendering and thread ownership

Streams and parsing remain on workers. Bounded queues feed UI timers; wx controls are changed on the UI thread. The online board skips complete rendering for clock-only updates. Spectator dialogs compare the displayed cursor before and after a batch, render the board only when that cursor changes, and update game metadata/history controls separately. Rendering uses the existing board projection and does not request focus.

These rules are covered by deterministic mocked-session tests. Network delivery delay is controlled by Lichess and broadcast source cadence; this implementation does not promise zero delay. Installed NVDA focus, speech and accessible-square updates still require the manual scenarios in [the accessibility checklist](nvda_accessibility_test_checklist.md).

`SpectatorCursor.update_live_batch()` validates revisions inside the cursor, applies only accepted snapshots and emits at most one source/display notification for a timer batch. The UI keeps only the latest accepted snapshot for metadata and move feedback, so stale queued snapshots cannot roll back the displayed snapshot or produce duplicate audio. Rendering is deferred during the batch and performed once after history reconciliation. Closing the dialog makes later timer calls no-ops.

## Root cause and regression evidence

The analysis bug came from coupling a transport revision to an analysis target. Every newer online snapshot rebuilt `BoardState` and notified position listeners, even when only clocks or metadata changed. Spectator updates had a related path: source callbacks were emitted for each snapshot, and live-position changes could clear the dialog's result, selected engine line and variation navigator. `EngineAnalysisController` correctly treated a genuine target notification as invalidation, but it had no semantic defense against redundant callbacks.

The fix preserves monotonic revisions for stale-event checks while comparing the source, history cursor and normalized position separately. Online history is reused for metadata-only snapshots; spectator source updates and displayed-position changes have separate subscriptions; pinned previews survive ordinary live progress; and the engine controller verifies its active `(source, position ID, FEN)` before cancelling. Regression tests cover completed results after clock/revision updates and a confirmed live move while an engine preview stays pinned. The engine-line invalidation bug's reproduction in a real installed NVDA session remains unverified.

## Read-only Lichess sample, 2026-12-08

Dynamic probing used the existing opt-in scripts against the public API; no account mutations or moves were sent. An ordinary active public game and an active Arena game both returned an initial description followed by authoritative FEN/move updates. The Arena sample included a `fromPosition` starting position. A public game stream replayed 28 moves on two reconnects with an identical UCI prefix and final FEN when no new move occurred, confirming the need to deduplicate reconnect replay.

An authenticated official broadcast check loaded a round marked live and its first selected game in the installed NVDA add-on. NVDA prepared the spoken confirmation naming both players and saying the latest available position was move 20. A fresh read-only connection to that round's stream yielded seven complete game PGNs. The installed parser accepted all seven; each carried a valid game identifier, confirmed move history, and white and black `%clk` comments. This confirms the current full-PGN framing and clock parsing for the initial stream snapshot. The ten-second capture ended on a read timeout before a new move arrived, so incremental move-to-board timing and clock replacement on a later move were not observed in this run.

The first UI session displayed a terminal stream error about a missing game ID and returned from the board. The same installed parser and round then parsed seven full games on a fresh stream without that error; the failing payload was not captured, so its cause remains unresolved. NVDA's MCP bridge became unreachable during the subsequent reload attempt. The connected account's read-only `/api/account/playing` response contained zero ongoing games and was reconciled as authoritative, but the bridge outage prevented a practical local-engine run in the spectator board. No engine result was requested or presented.

The probe scripts are read-only and opt-in. See [the Lichess API notes](lichess_api.md) and the sanitized captured responses in `tests/fixtures/lichess/real/`. All game IDs and player names are omitted from this summary.

## Synthetic queue benchmark

`python scripts/benchmark_broadcast_updates.py --queue-capacity 2048` measured the bounded in-memory broadcast event queue on the Windows development host, with synthetic payloads and no network, wx, or NVDA. In this run, 1,000 events were accepted and drained in four batches with a peak queue of 1,000, 23.2 ms total enqueue-plus-drain time, and 644,200 bytes traced peak memory. At 500 events, two batches drained a peak queue of 500 in 10.6 ms with 396,930 bytes traced peak memory. The script's batch render value is a projection (one active-viewer update per timer batch), not an instrumented native rendering or accessible-name count. These figures are host-specific measurements, not a latency guarantee. UI rendering, square-name changes, concurrent engine workload and NVDA worker shutdown still require runtime instrumentation and acceptance testing.

## Clock-only updates

Remote clock state belongs to source sessions and uses the shared monotonic `SynchronizedClock`. The UI timer reads an atomic white/black pair and updates only the clock label when its text changes; it does not rebuild square controls, alter the displayed cursor, notify engine target listeners, or move focus. A metadata-only or clock-only update cannot invalidate a running analysis or a pinned variation. Clock commands query the same projection; they make no network request. See [clock synchronization](clock_synchronization.md) for exact, estimated, stale and historical behavior by source.

Engine questions resolve against the position currently displayed: live source, selected history entry, hypothetical branch node, or the current square-inspection position inside an engine preview. V, G and candidate shortcuts use this same target in View and Analyze. Returning from a preview restores the prior source or branch cursor; a live-following display then resumes at the newest confirmed move. Clock and metadata refreshes do not replace that target, restart its calculation, or move focus. Automatic analysis can follow the current position independently of whether its completed results are spoken; explicit questions remain answerable when unsolicited announcements are disabled. Background prefetch does not announce results or advance a cursor.

Typing a legal SAN/UCI move while the displayed source is in eligible View mode validates against that displayed FEN before entering Analyze. From an engine preview, the move is applied after materializing only the cursor's inspected prefix; the source reader and its confirmed history remain untouched. `live` is still the explicit spectator action for returning to the newest received position.
