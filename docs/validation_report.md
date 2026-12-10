# Validation report — asynchronous migration

This is the reproducible record of what has been checked for the structured
concurrency and Phase 3 stabilization work, and — just as importantly — what has
**not**. Numbers below reflect the latest verification on Windows 11
(`phase3/async-consolidation-lifecycle`).

## 1. Environment

| Item | Value |
| --- | --- |
| NVDA | 2026.3.1 (installed, `C:\Program Files\NVDA`) |
| NVDA embedded CPython | 3.13.17 (`python313.dll`) |
| Development Python | 3.13.17 (scoop) |
| Platform | win_amd64 |
| Test framework | pytest 9.0.2 (+ anyio plugin), `pythonpath = ["addon"]` |
| Static analysis | Ruff (`line-length 110`, target py3.11), Pyright 1.1.414 (basic) |
| Build | SCons 4.10.1 |

## 2. Commands and results

| Command | Result |
| --- | --- |
| `python -m pytest` | **1936 passed, 7 skipped** (25.37 s; includes 21 `test_phase3_regressions.py` + `test_real_transport_async.py` + 12 `test_interpreter_exit.py`; skipped are opt-in live Lichess tests + 1 in `test_board_workspace.py`) |
| `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` | All checks passed (0 errors) |
| `python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application` | **0 errors, 0 warnings, 0 informations** (CI type-check gate) |
| `python -m pyright addon/globalPlugins/accessibleLichess` | 254 errors, 3 warnings (missing NVDA/wx modules outside NVDA and pre-existing UI/core typing issues) |
| `python scripts/check_architecture.py` | Architecture boundaries passed (includes Phase 3 UI/process-safety contracts) |
| `python scripts/check_nvda_runtime_compatibility.py` | NVDA runtime compatibility check passed (`redb.pyd` x86_64 vs `C:\Program Files\NVDA`) |
| `scons` | Built `accessibleLichess-0.1.0.nvda-addon` (3,693,746 bytes / 3.52 MiB) |
| `python scripts/validate_addon_package.py` | Validated `accessibleLichess-0.1.0.nvda-addon` |
| Phase 3 scale benchmark + 30-cycle stability + 6 subprocess isolation experiments | Passed cleanly (see §3 and §4a) |
| Live installed NVDA acceptance | Not run in this session (NVDA 2026.3.1 was running without authorization to reinstall/restart user's primary screen reader) |

## 3. Phase 3 benchmark & stability measurements (Python 3.13.17, win_amd64)

Measured with real `ApplicationRuntime`, `BlockingWorker` (`ChessBeacon database`), `redb` 0.6.0, `CompletedGamesRepository`, and `GameExportRepository` on 50,000 indexed completed games:

| Metric | Value |
| --- | --- |
| Non-blocking `runtime.start(wait=False)` return latency | 1.748 ms (ready in 1.753 ms) |
| `LichessPlatform(..., defer_store_open=True)` constructor | 0.814 ms (UI never waits for `redb`) |
| Asynchronous `platform.initialize_async()` (`redb` open/schema/restore) | 7.002 ms |
| First page query (`limit=50`) at 100 / 1,000 / 10,000 / 50,000 games | p50: 2.533 / 2.561 / 2.541 / 4.407 ms (p95 <= 5.455 ms); repo snapshot capped at 50 rows |
| Keyset cursor pagination (`cursor`, `limit=50`) at 100 / 1,000 / 10,000 / 50,000 games | p50: 2.546 / 2.579 / 2.646 / 2.883 ms (O(1) keyset seek) |
| Filtered query (`opponent_query` + `color`, `limit=50`) at 100 / 1,000 / 10,000 / 50,000 games | p50: 4.191 / 41.432 / 475.744 / 451.191 ms (off UI thread on `ChessBeacon database` worker) |
| Python heap peak across 50,000-game benchmark (tracemalloc) | 4.33 MB (native process Working Set RSS: 59.68 MB at 100 -> 126.76 MB at 50k -> 60.99 MB after teardown) |
| Off-UI persistent PGN retrieval + `PGNReview` build | p50 2.066 ms, p95 2.496 ms |
| UI cancellation (`submission.cancel()`) latency (20 trials) | p50 0.022 ms, max 0.040 ms |
| 30-cycle stability sweep (page/filter + scope retire) + shutdown | 0 surviving tasks, 0 surviving workers, `store_closed=True`, `threads_before=5 -> threads_after=1`, `shutdown_clean=True` in 25.051 ms |

Wait times and latency targets for live Lichess traffic and native wx rendering under an installed NVDA restart remain unmeasured until an authorized installed-NVDA pass runs.

## 4. Test suites

| Suite | What it proves |
| --- | --- |
| `tests/unit/test_application_runtime.py` (22) | admission, refusal without creating coroutines, essential work, cancellation, stubborn tasks, one deadline, reload re-arm, generation retirement, shutdown hooks, default executor, and the diagnostics contract (start, cancel request, cancelled task, shutdown window with a task count, incomplete shutdown naming its survivors) |
| `tests/unit/test_async_transport.py` (7) | real loopback HTTP: finite request, 404 passthrough, credential isolation, chunked NDJSON, silent-stream cancellation < 500 ms, read-timeout mapping, client lifecycle |
| `tests/unit/test_async_client.py` (22) | payload parsing, error vocabulary mapping, 429/Retry-After, reconnect policy, cancellation cleanup, the coroutine completed-game client (the incremental window query string, the `should_stop` fence ending collection after one row, invalid batch requests rejected, the single-game JSON export path), and the coroutine PGN export (path plus accept header, empty body rejected, bad id rejected, a public export left unauthenticated) |
| `tests/integration/test_async_lichess_live.py` (3, opt-in) | the production async stack against the real Lichess API: TLS user lookup, broadcast index JSON, and cancelling a live game stream in under 2 s |
| `tests/unit/test_async_streams.py` (16) | account events ordering/dedupe/terminal auth, retry-then-success, non-blocking close, game snapshots and game-id rejection, broadcast completion/dedupe/cancel/404 |
| `tests/unit/test_platform_runtime.py` (9) | platform creates the async transport only with a runtime, registers it as a shutdown hook, builds the async event service from the token, chooses the async tournament-discovery implementation (with the shared memory cache) only when a runtime exists, creates both blocking contexts and hands the bundle to every store-backed and account service, retires them at shutdown, has no contexts without a runtime, and keeps the persistent store open until `close_store()` so a cancelled completion cannot write to a closed store |
| `tests/unit/test_retirement_pool.py` (7) | the pool costs no thread until a close is retired (lazy creation, exactly the bounded pool size afterwards), pool registration, off-thread close, join on shutdown, dropped work after shutdown, idempotent and bounded shutdown |
| `tests/integration/test_async_stream_stability.py` (1) | 15 cycles x 3 stream kinds against a loopback server: every close returns the runtime to idle, thread count stays flat, 45 tasks finished, median close-to-idle 14 ms (includes the idle-poll granularity; raw cancellation is 0.5 ms in the transport tests) |
| `tests/integration/test_interpreter_exit.py` (10) | **subprocess** exit: runtime only, cancelled silent stream, a pending request inside the coroutine gateway scheduler, a platform lifecycle (which owns the scheduler and both blocking contexts), a `redb` store opened/written/closed, account-event monitoring connected to a silent stream, an active challenges refresh pending when shutdown begins, an active completed-games batch pending when shutdown begins, an active broadcast index refresh pending when shutdown begins, and three native calls queued on a blocking worker — every case exit 0, clean, 0 survivors, and no runtime or worker thread left in the process |
| `tests/integration/test_repository_sync_stability.py` (1) | 25 consecutive challenges refreshes on a real runtime: every cycle publishes fresh state, `wait_for_idle` succeeds, `active_count()` is 0, the thread count does not grow, the bounded submission history stays under its limit, and the final shutdown is clean with no survivors |
| `tests/unit/test_blocking_worker.py` (12) | the owned synchronous contexts: execution on the worker's own thread with its counters, serialization (one call at a time, peak concurrency 1), bounded admission (a second call waits for the window), exception delivery to the awaiting coroutine, cancellation that skips a call still queued (and the durable variant that runs anyway), a close that drains accepted work in order and then refuses new work, a close that reports an uninterruptible call instead of claiming success, idempotent start/close, the no-runtime default-executor fallback, per-domain routing, and a runtime that creates a worker, runs work on it and retires it at shutdown |
| `tests/unit/test_broadcast_client_async.py` (9) | the coroutine broadcast client's authenticated reads: round and tournament details scheduled through the coroutine gateway with the account partition and the `study:read` credential, the payloads parsed into the same models as the thread client, one wire request for two calls (shared memory cache), the round PGN export's `clocks=1` request and validated games, a body that parses into no game rejected, the search query and page, a `get_json`/`get_text` failure propagated unwrapped, and cancellation that leaves nothing cached |
| `tests/unit/test_broadcast_browser_async.py` (12) | the browser's discovery reads as runtime tasks: a round load completes through the injected dispatch, a failure reaches the completion instead of raising, a newer request supersedes the older one which is cancelled and reports nothing, closing the browser cancels pending reads, a completed-round PGN load returns its games, the export writes its file and refuses to write on an empty round, the public index loads as a task and never touches the thread executor or the retirement pool, a search publishes its page the same way, the runtime-less index load still uses the executor, and both fallback reasons (no runtime, no credential) report that the browser cannot submit |
| `tests/unit/test_sync_service_clear_cache_async.py` (5) | clearing the downloaded cache as a runtime task: the redb call runs on the owned `ChessBeacon database` thread (not the loop, not the caller), the in-memory caches are invalidated on the loop afterwards, a game-library clear also invalidates the history, a store failure reaches the completion without discarding usable memory, the synchronous fallback still answers inline, and a submission refused by shutdown reports that the caller must fall back |
| `tests/unit/test_architecture_boundaries.py` (21) | import boundaries, event-loop ownership, raw-thread budget ratchet, the to_thread budget (now exactly the blocking fallback and the bounded PGN file write, so a repository that regresses to the default executor is rejected) and the thread-pool budget |
| `tests/integration/test_broadcast_discovery_stability.py` (1) | 12 cycles of complete / supersede / close-mid-read through the real runtime at the browser boundary: the superseded read reports nothing, the newest read delivers exactly one result per cycle, a parked read is cancelled on request, the runtime returns to idle after every cycle, the thread count never moves, the thread executor is never reached (so every read really was a coroutine), and the final shutdown is clean with 0 survivors and no ChessBeacon thread left |
| `tests/unit/test_stream_interrupt.py` (4), `test_main_thread_watchdog.py` (5) | the original freeze and the watchdog regressions |
| `tests/unit/test_async_gateway.py` (14) | coroutine scheduler: result delivery, single-flight reads (one wire call for two waiters), mutations never deduplicated, priority order with a blocked worker, priority upgrade when a reader joins a queued call, bounded concurrency, fail-fast 429 from a cooldown and from the work, cancelling the last waiter cancels the work while cancelling one waiter does not, bounded queue refusal, cross-thread `close()` cancels in-flight work and refuses new requests, clean runtime shutdown with no surviving task |
| `tests/unit/test_async_tournament_watch.py` (13) | Arena discovery as runtime tasks: cache-first index (one request, shared 15 s freshness), the index read scheduled through the gateway, superseding a refresh (only the newest result is published), deduplicated game events and 50-event progress, quiet-stream cancel in < 0.5 s with the response closed, non-blocking close, one error event per failure, no events after `cancel_games()`, invalid tournament id rejected without a submission, drop-oldest publishing that never blocks the loop, and rollback when the runtime refuses the submission |
| `tests/unit/test_challenges_repository_async.py` (6) | the first repository on the coroutine model: refresh published from a runtime task (with the token/account passed to the factory), a forced refresh during flight runs again after completion, a superseded refresh cannot publish, a failure keeps the previous rows and records the error, `close()` cancels an in-flight refresh and clears the flag, and a runtime-less repository still uses the thread executor path |
| `tests/unit/test_lichess_challenges.py` (5) | challenge validation and mutations, the shared list parser, and the coroutine client: parse, schedule through the recording gateway with the account partition, and reuse the fresh cache |
| `tests/unit/test_active_games_repository_async.py` (6) | the fair-play reconciliation read on the runtime: an authoritative success publishes the rows and reconciles the protected active-game set, `reconcile_policy=False` leaves policy and marker untouched, a failure marks activity unknown, persists the marker and keeps the rows, a superseded refresh cannot publish or reconcile, `close()` cancels and clears the flag, and a runtime-less repository keeps the executor path |
| `tests/unit/test_lichess_games.py` (4) | ongoing-games parsing (shared parser), malformed entries rejected, and the coroutine client: scheduled through the gateway with `nb` params and the account partition, never deduplicated |
| `tests/unit/test_arena_repository_async.py` (7) | the public Arena index on the runtime: a refresh publishes and persists the *current* `ArenaTournament` payload, a restored dataset round-trips through that same shape, an old payload shape restores as empty rather than failing, a failure keeps the rows without a second write, a superseded refresh cannot publish or persist, `close()` cancels, and a runtime-less repository keeps the executor path |
| `tests/unit/test_completed_games_repository_async.py` (13) | the persistent completed-game history on the runtime against a **real** `redb` store: a batch refresh persists and publishes from a runtime task (token/account reached the factory), a full first page is published as `partial` rather than `complete`, the next batch uses the persisted boundary as its `since` window, older pages use the `until` window and mark exhaustion, the account/session fence is asked between streamed rows, a superseded batch cannot publish its rows, a failure keeps the previous rows and records the error, `close()` cancels an in-flight batch and withdraws "refreshing", a `GAME_FINISH` event inserts one game, a failed game-finish lookup falls back to a recent refresh, and a runtime-less repository keeps the thread path |
| `tests/unit/test_my_games_controller_async.py` (5) | My Games opens a PGN as a runtime task: the blocking method is never used, a cached game opens with no task, a failure reaches the error callback and clears the notice, `close()` cancels an in-flight download, and a runtime-less controller still uses the executor contract |
| `tests/unit/test_game_export_repository_async.py` (10) | the on-demand PGN export on the runtime: a download persists and the next read is served from cache without a request, a cached game needs no request at all, `force_refresh` bypasses the cache, a signed-out export uses the public client (no borrowed token), an empty export and an invalid PGN are rejected without persisting, cancelling the task abandons the download and persists nothing, `save_pgn_async` writes the export atomically (and a rejected export writes no file), and a runtime-less repository keeps the synchronous path |
| `tests/unit/test_broadcast_index_async.py` (6) | the official broadcast index on the runtime: a refresh publishes and persists from a task, a superseded refresh cannot publish, a failure keeps the rows and records the error, `close()` cancels and withdraws "refreshing", a runtime-less repository keeps the executor path, and the coroutine index client reuses the shared memory cache (one wire request for two calls) |
| `tests/unit/test_account_service_sign_out_async.py` (5) | signing out as a runtime task: the revocation runs on the loop and reports completion, a failed revocation still signs out locally with the local-only message, a refused sign-out (active game) never starts a task, `close()` cancels an in-flight sign-out and still clears the saved token, and a runtime-less service keeps the executor path |
| `tests/unit/test_account_service_restore_async.py` (5) | saved-account restoration as a runtime task: the verified account is committed (id, username, scopes), a transient failure keeps the cached identity for offline viewing, a revoked token is reported without an identity, `close()` cancels the restore without fabricating a signed-in state, and a runtime-less service keeps the executor path |
| `tests/unit/test_phase3_regressions.py` (21) | Complete Phase 3 regression matrix covering CB-34..CB-53 (shutdown truth, DB owner lifecycle, physical worker bounds, exit signals, task-creation cancellation, dispatch cooldown, shared rate-limit authority, 50k bounded My Games projection & query supersession, deferred store/runtime startup, off-UI PGN review, non-blocking account creds, per-timestamp DST offsets, generation-fenced direct navigation, single shutdown deadline, scope isolation, lock-free listener publication) |
| `tests/integration/test_real_transport_async.py` (1) | Real HTTPX loopback transport: finite JSON GET, chunked NDJSON streaming, <1 s silent-stream cancellation vs 10 s timeout, and HTTP 429 cooldown enforcement before subsequent dispatch |
| `tests/integration/test_interpreter_exit.py` (12) | Fresh subprocess interpreter-exit verification across normal, silent-stream, pending request, `redb` store, account stream, repository sync, batch commit, broadcast index refresh, platform lifecycle, pending blocking work, failed shutdown hook, and `async finally` + 2-generation reload transitions |
| Full suite | 1936 passed, 7 skipped |

## 5. Runtime evidence inside NVDA

Recorded in `docs/nvda_runtime_compatibility.md`: module availability was checked
with `importlib.util.find_spec` **inside the running NVDA process**, and
`scripts/nvda_asyncio_probe.py` ran there on a background loop — TaskGroup,
`except*` propagation, `asyncio.timeout`, loopback HTTP, chunked NDJSON, silent
stream cancellation in 0.6 ms, client close in 0.0 ms, loop thread exit with 0
pending tasks. The Windows Application log showed no crash for that period.

This is a compatibility demonstration, not acceptance testing of the add-on.

### Installed-build session observed in `nvda.log` (2026-12-10, 15:59:12 onward)

The current build **is** installed (`%APPDATA%\nvda\addons\accessibleLichess`,
payload written 15:58:54, containing the spin-control fix). What its own
diagnostics show in a 19-minute live session, read through the NVDA MCP bridge:

| Observed | Evidence |
| --- | --- |
| Global plugin initialises | `ChessBeacon startup: lifecycle_generation=2 runtime_generation=2 phase=running` |
| Owned runtime starts (once) | `ChessBeacon runtime: started name=ChessBeaconRuntime generation=1`, `chessbeacon_event kind=runtime_started` |
| Both blocking contexts start | `blocking worker 'ChessBeacon database' started (capacity=8)`, `'ChessBeacon credentials' started (capacity=4)`, two `blocking_worker_started` events |
| redb is the active backend | `persistent storage initialized: backend=redb degraded=False path=...lichess_cache.redb` |
| An activity opens and is announced | `Speaking ... 'ChessBeacon', 'dialog', 'Arrows: move square...'` (twice) |
| Board commands are accepted | 28 × `chessbeacon_event kind=command_completed outcome=accepted` |
| Engine analysis runs to completion | 2 × `analysis_job_started` and 2 × `analysis_job_completed` |
| No add-on failures | 78 tracebacks in the session, **all** in NVDA core (`IAccessible._getCaretOffset`, `_getLineOffsets`, `UIAHandler`); zero mention `accessibleLichess`, zero `WARNING`/`ERROR` from the add-on |
| No crash after the install | Windows Application log clean from 15:59 onward (the 15:58:58 crash was the install transition itself) |

That is partial §60 evidence: plugin init (7), runtime init (8), redb active (9),
activity opens (11 in part), and no add-on error. Still unobserved: account
restore (10), My Games (11), broadcasts and a live round (12–14), the Escape
sequence (15), silent-stream cancellation (17), activity switching (18), Arena
(19), engine cancellation (21), sign-out (22), add-on reload (23), quit and
restart (24–25), shutdown diagnostics (26).

One defect was found in these logs and fixed: 286 of the session's 341
diagnostic events were `policy_denied` records produced by read-only capability
*queries* (the UI asks "may I use this?" on every render), which buried genuine
refusals and made a routine re-render look like a denial loop. Queries now pass
`record_denial=False`, and a recorded refusal names the capability instead of the
shared `capabilityAccess` action (`test_policy_service.py`, 27 tests).

### Broadcast round disconnect observed in `nvda.log` (2026-12-10, 17:36–17:47 session)

The user reported the broadcast stream dropping. The log shows exactly that, and
shows why it could not be diagnosed:

| Time | Evidence |
| --- | --- |
| 17:37:17 | `Watch Official Broadcast Game` … `Broadcast connection: Connected.` `Move 11: Black pawn from g6 to g5.` |
| 17:45:35 | same dialog, re-read: `Broadcast connection: Disconnected. Last confirmed position is available.` — still move 11 |
| 17:47:15 | `sync` command: `Following the latest confirmed position, move 12, white to move. The stream is disconnected; the last position is confirmed.` |
| whole session | **zero** add-on log records for the stream: no retry, no failure classification, no terminal reason. The round kept producing moves after the app stopped receiving them |

Root cause as far as the code supports it: the live round reader parsed each
game block with the strict PGN framer, and any `ValueError` from it (a variant
board in the same round, an illegal move line, a partially delivered game)
propagated to `AsyncStreamRunner`, whose classifier maps `ValueError` to
`StreamFailure.PROTOCOL` — a **terminal** failure. One bad block anywhere in the
round therefore ended the whole stream, permanently, with `retry_available=True`
but no automatic recovery; and no code path logged the classification, so the
event left no trace. Both halves are fixed: live readers skip and log an
unparseable block (only a response with *nothing* parseable still terminates, so a
permanently unusable response cannot loop), and both runners log every retry and
terminal stop with the stream's identity. The next occurrence will name its cause
in `nvda.log`. This is a code-supported diagnosis, not a reproduction: the
installed build still predates the fix until the package is reinstalled.

### Broadcast stream inspected in the running NVDA (2026-12-10, 19:33–19:45 session)

The next live session was inspected through the NVDA bridge with the previous
fix already installed. The stream stayed up, and the remaining defect showed
itself in the log and on the wire:

| Time | Evidence |
| --- | --- |
| 19:33:37 | `HTTP Request: GET https://lichess.org/api/stream/broadcast/round/S4C6oJ1k.pgn "HTTP/1.1 200 OK"`; dialog connection status `Connected.` |
| 19:35:16 | add-on WARNING `Skipping an unparseable Lichess broadcast PGN update; the round stream stays open`; python-chess `ERROR … illegal san: 'e4' in r1bqkb1r/pp2pppp/2np4/2pnP3/3P4/2P2N2/PP3PPP/RNBQKB1R w KQkq - 0 6` |
| 19:35:48 → 19:45 | still `Connected.`, one stream request total (no reconnect): the strict-framer fix held |

The parse failure was not a bad move. A raw capture of the same endpoint showed
every update is a *complete* game PGN, and that Lichess sometimes repeats the
snapshot with the first tag line indented: `b' [Event "FIDE World Chess
Championship Match"]'`. The async reader hands the framer non-empty lines only,
so the blank line between games never arrives and `[Event ` was the only
boundary; an indented header did not match, so the repeated snapshot was
appended to the previous one, its move list restarted at move 1, and python-chess
correctly rejected a legal move at ply 10. The block was then skipped, so the
app's confirmed position fell behind the live game until the next snapshot.

The framer now starts a new game block on **any tag line** once movetext has
begun, and strips each line first, so leading whitespace cannot hide a boundary.
Regression tests: `test_broadcast_pgn_framer_splits_a_repeated_snapshot_with_an_indented_header`,
`test_broadcast_pgn_framer_splits_blocks_that_start_with_another_tag`,
`test_broadcast_stream_parses_a_repeated_snapshot_with_an_indented_header`.
Mutation check: restoring the old `[Event ` rule reproduces the same two
signatures — `illegal san: 'e4'` and `Stream broadcast-round round001 stopped:
reason=protocol failure=protocol`.

### Round never loads after a restart (2026-12-10, 19:42–19:48 session)

After NVDA restarted with the tag-boundary fix loaded, the user reported the
round still not loading. The bridge showed a stream that had *received* the
snapshot and published nothing:

| Evidence | Value |
| --- | --- |
| `GET /api/stream/broadcast/round/S4C6oJ1k.pgn` | `200`, response `num_bytes_downloaded=1333`, `is_stream_consumed=True` |
| service state | `connected=True`, `finished=False`, `_revisions={}`, queue empty |
| dialog | `No games loaded in the selected broadcast round yet.` / `Connected. Waiting for round games.` |
| fresh request with the same client | first line after 0.82 s, so the network, token and client were fine |

The data was in the process and the framer had it buffered: the async reader
drops every blank line, so the framer's blank-line flush never runs, and the
next `[Event` block only comes with the *next move*. A quiet round therefore
left the opening snapshot in the buffer for minutes — "connected, waiting for
round games" although the game was already in the response.

The framer now also flushes when a movetext line ends with the game's result
token (`*`, `1-0`, `0-1`, `1/2-1/2`), which every Lichess round update carries.
Verified live inside the running NVDA, not only in pytest: a probe using the
app's own client and runtime started a real `AsyncBroadcastRoundStreamService`
for the same round and published `game revision=1, 23 moves` while the stream
stayed open; reloading the dialog then showed `Showing 1 game.` with `12. Nc3`.
Regression tests: `test_broadcast_pgn_framer_emits_a_finished_game_without_a_following_block`,
`test_broadcast_pgn_framer_does_not_emit_a_game_mid_movetext`,
`test_broadcast_stream_publishes_the_first_snapshot_while_the_round_is_quiet`;
with the flush removed the last one reproduces the live symptom (no event for
the whole 3 s window, stream still open) and the framer test sees an empty
result. The dialog's already-open stream needed one round reload to pick the
new code up; a restart loads it from disk.

### Engine analysis crashed in the watched game (2026-12-10, 19:52–19:58 session)

Three identical errors in `nvda.log` while the broadcast game window was open:

```
ERROR - unhandled exception (19:52:37.106) - MainThread:
  File "...\ui\spectator_dialogs.py", line 2006, in _on_key
    self._run_workspace_command(command)
  ...
  File "...\ui\spectator_dialogs.py", line 2850, in _start_analysis
    self._current_engine_options,
AttributeError: 'WatchGameDialog' object has no attribute '_current_engine_options'
```

The engine refactor had put `_current_engine_options` on `WatchLiveDialog` only,
while `WatchGameDialog` calls it from `_start_analysis`, `_start_exploration`,
`_analyze_branch_position` and the presenter's verbosity lambda — so every
analyse request in a watched game died before the engine started. Both dialogs
now inherit the lookup from one `_EngineOptionsSource` mixin.

An AST audit of both dialogs found a second casualty of the same refactor:
`_create_spectator_stream` was defined on the browser dialog but called by
`WatchGameDialog.__init__` for a non-broadcast game, so opening a Lichess Arena
game would have raised `AttributeError` during construction. It moved to the
dialog that owns `self.stream`. A missing-engine guard now matches the main
board window ("Choose an installed UCI engine executable first.").

Verified live inside the running NVDA with the fixed class patched into the
open window: the engine (Stockfish 19, resolved through the selection service)
started and completed `analysis_job_completed outcome=succeeded`, `depth 22`,
1,904,971 nodes, three variations; after returning the cursor to the live
position the automatic analysis re-ran and analysed the live FEN (`best move
dxe5`, depth 21). The earlier "move 1" announcement was correct: the log shows
23 "Back" steps in 1.2 s (key auto-repeat), so the viewed position really was
move 1. Regression tests: `test_spectator_dialog_engine_options.py` (4) and
`test_spectator_dialog_wiring.py` (3); dropping the mixin reproduces the exact
live `AttributeError`. The installed build predates this fix until reinstalled.

### Automatic engine speech is now a saved policy (2026-12-10, evening session)

Automatic announcements used to be hard-coded in each handler (`"Analysis
complete. …"` on every result, always full detail, with only a
navigation-time suppression flag), so a user who wanted less chatter had no
control short of turning analysis off. The policy is now one saved value:

| Setting | Values |
| --- | --- |
| Automatic engine announcements | Off, Best move only, Evaluation and best move, Full line |
| Repeat engine announcements | Every completed analysis, only when the position changes |

- Model and persistence: `EngineAnnouncementPolicy` in `engine/models.py`, two
  `option(...)` keys in `chessbeaconEngine`, loaded and saved with the rest of
  the engine settings, and defaulting safely when an older configuration lacks
  them.
- Presentation: `presentation/engine_announcements.py` owns the mode wording,
  the planner and the read-back sentence; the presenter gained `best_move_only`
  and `evaluation_summary`.
- Wiring: the main Engine analysis section and the Watch Game engine box both
  edit it, and both save every change immediately. Both board workspaces and
  both spectator windows read the *saved* policy when a result arrives, so a
  change made in a watched game applies to the offline board on its next
  result and an older dialog cannot write a stale value back.
- Explicit requests (`V`, `G`, `eval`/`best`, candidate selection) and
  error/cancellation feedback ignore the policy.

Verified live inside the running NVDA (repository modules loaded in-process,
real result `Be7`, position `KZhwFyVX:33`):

```
off         -> null
bestMove    -> Analysis complete. Best move: Black bishop to e7.
evaluation  -> Analysis complete. Best move: Black bishop to e7. The position is equal.
line        -> Analysis complete. First choice: Black bishop from f8 to e7. The position is equal.
once, 1st   -> Analysis complete. First choice: Black bishop from f8 to e7. The position is equal.
once, 2nd   -> null
saved       -> announceMode=bestMove, announceTrigger=positionChange
reloaded    -> Engine announcements: best move only, once per position.
```

Tests: `test_engine_announcements.py` (15) covers modes, triggers, the
no-lines message, validation, label mapping, read-back and the settings
round-trip including an older configuration; `test_history_navigation_engine_speech.py`
gained four tests for the workspace and spectator result paths plus the Watch
Game save handler. The new wx choices themselves need one NVDA restart with the
rebuilt package before they can be exercised through the UI.

### `best 4` refused beyond the configured MultiPV (2026-12-10, 20:43 session)

The command grammar accepted `best 1`–`best 128`, but the handler only looked at
the lines the last search had returned. With the saved MultiPV at 3, the running
build answered `best 4` with:

```
Only 3 candidate moves are available for this position; choice 4 is unavailable.
```

captured live from the open Watch Game window. The engine was not the limit: a
single search of the same position with `multipv=4` returned four complete
variations (`choice 4 = Bf4 a5`).

`best N` is now a request rather than a claim: when N is larger than the current
result, the position is searched once more with at least N candidates
(`resolve_candidate_search`, bounded by 1–128), the saved MultiPV is untouched,
and the answer is announced when it arrives. When no analysis is running,
`best N` starts that search instead of saying none is available. Only one
widened search is attempted, so a position with fewer legal moves reports
"Only N candidate moves are available" instead of looping. Branch evaluation is
left alone, because widening there would answer from a different position.

Tests: `test_candidate_requests.py` (12) covers the one-off widening, rank
validation, both dialogs, the no-analysis path, the single retry and the
already-present case. A pre-existing order dependency in
`test_ui_presentation_boundaries.py` surfaced while adding these (an earlier UI
import cached `command_field` against a different fake `wx`); that test now
re-imports the module it measures.

### Alt+number needed an exploration, and lengths counted plies (2026-12-10, 20:59 session)

Two related complaints: **Alt+1..Alt+8 did nothing**, and a length like `(4)` should
mean four complete moves, not four plies.

Reproduced live in the open Watch Game window: pressing **Alt+1** spoke

```
No engine line is selected
```

with `analysis_modes.engine_line_viewer = None` and three candidate lines in the
current result. The shortcut dispatches `analysis_select_line`, which needs the
viewer that only a staged `lines` exploration (or clicking a candidate) created,
and `_require_valid_engine_line_context()` raised before the friendly
"Explore a line first" message could be returned. So the mapping was fine — it
had nothing to select.

Fixes:

- The dialogs turn the current analysis result into a line viewer, so Alt+N opens
  that rank immediately; with no result, the position is searched for that many
  lines (`select_line` pending action) and the line opens when the search lands.
  This reuses the `resolve_candidate_search` widening added for `best N`.
- `analysis_select_line` checks for a missing viewer before the context guard, so
  the message is "Explore a line first, for example lines 4(4)." rather than a
  raised `ValueError`.
- Lengths count complete moves: `(4)` is four moves (eight plies), `p` counts
  plies (`(4p)`), and `m` is still accepted for commands written before the
  change. Speech says "looking 4 moves ahead" and never mentions plies; an odd
  explicit plies length is spoken as a half move.

Tests: `test_candidate_requests.py` gained six Alt+number tests across both
dialogs (open from result, search when empty, open when the search arrives);
`test_commands.py` states the move/ply rule explicitly; `test_board_workspace.py`
covers the friendly missing-viewer message; exploration length expectations were
updated across the workspace, command, speech and feedback tests.

### Watched broadcast board froze while the round kept moving (2026-12-10, 21:26 session)

The previous session's log (`nvda-old.log`, 28.7 MB) was analysed after the user
reported a stale board. Findings:

| Evidence | Value |
| --- | --- |
| broadcast round stream | one `GET /api/stream/broadcast/round/S4C6oJ1k.pgn` at 20:52:10, `200`, never reconnected, no one-shot round PGN fetch (no resync) |
| add-on warnings during the session | none: no stream stop, no skipped update |
| app snapshot | 52 plies at 21:26 and still 52 at 21:28 |
| live round PGN afterwards | 56 plies |
| `source_changed` / analysis starts per minute | 7–20 per minute while the user pressed `Shift+D` at 20:59–21:24, then **0** at 21:26–21:28 |

The stream was healthy and the app was receiving moves, so the fix is about
convergence, not delivery: broadcast application had silent drop paths and no
recovery. `apply_broadcast_game` rejected a snapshot whose history could not
extend the local one, and the watcher depended entirely on pushed snapshots, so
a lost push or rejected update froze the board until another update happened to
fit.

Fixed: the dialog timer reconciles against the round session's authoritative game
every tick, so a lost push is applied within a tick; a snapshot that cannot
extend the local history is adopted from the stream with a spoken correction
instead of being dropped.

**Clock behaviour restored.** The first version of this fix also made
`next_move()`/`latest_position()` resume following live when they landed on the
live end. That changed what the clock shows: a pinned history position uses the
confirmed historical clock reading at that ply, while the following view uses
the live/estimated clock. The user reported the clock behaviour as broken, and
that part is reverted: history navigation always pins, `End` stays on the latest
position confirmed by PGN history with its confirmed clocks, and `Home`/Return
to Live is the explicit switch back to following with live clocks. The tests now
assert that pinning (`test_history_navigation_stays_pinned_even_on_the_newest_move`,
`test_latest_known_position_stays_pinned_for_confirmed_clock_readings`).

Tests for the freshness part: `test_broadcast_freshness.py` (3) covers
shorter-snapshot adoption, timer reconciliation of a lost push and the no-op
case. `1931 passed, 7 skipped`, Ruff clean, architecture check passed, package
rebuilt and validated. The running build at the time of this report predates the
revert until reinstalled.

### Broadcast clock was frozen and hid behind the engine board (2026-12-10, 21:48 session)

The user reported that at a Black move the clock was not ticking locally and was
stuck. Inspected live through the bridge while the watched game was open:

| Evidence | Value |
| --- | --- |
| view | `following_live=True`, ply 55, snapshot FEN turn `b` |
| clock measurement | `active_color=None`, `running=None`, `freshness=RETAINED`, received 135.9 s earlier |
| clock reading | state `WAITING`, freshness `RETAINED`, `observation_age_ms=135923` |
| clock label | empty, because an engine line preview was open (`_variation_navigator` set) |

Two contract defects, both now fixed:

1. `BroadcastRoundSession._update_clock_locked()` only assigned the running side
   after a *newly confirmed move*. The first measurement (round PGN install, or
   the first snapshot) therefore stored `running=None`, which
   `SynchronizedClock.reading()` refuses to decrement, so the clock stayed at the
   annotation value until another move happened — and the label never ticked.
   The contract is now: a live broadcast game is on the clock for the side to
   move as soon as a measurement carries clock values and a usable position;
   each distinct measurement rebases the countdown; repeated identical updates
   keep their identity and do not restart it; an update that only changes the
   paused side keeps the running side's anchor, so a countdown cannot jump back
   up; completed games stay frozen.
2. `_clock_text()` returned nothing whenever an engine line preview, analysis
   branch or restored view was open, so the clock vanished while analysing. The
   label is now bound to the game source position: it shows the ticking live
   reading at the latest confirmed position (even when the cursor is pinned
   there), the confirmed historical reading on an older ply, and never binds to
   the temporary engine board, which has no clock.

Verified live in-process against the real game (55 plies, Black to move, clock
annotations 2,634,000 / 4,447,000 ms): the fixed session reports
`active=black`, `state=ESTIMATED`, White unchanged, Black `-5000 ms` after five
seconds. Previously it reported `active=None`, `state=WAITING`.

Tests updated to the new contract:
`test_broadcast_clock_ticks_from_the_first_snapshot_and_rebases_on_new_measurements`,
`test_a_paused_side_clock_change_does_not_restart_the_running_countdown`,
`test_cb55_initial_live_broadcast_ticks_for_the_side_to_move`, and two new label
tests (`test_the_live_clock_label_ticks_even_when_the_view_is_pinned_at_the_latest_position`,
`test_an_older_reviewed_ply_still_shows_its_confirmed_historical_clock`); the old
"suppress the variation clock" test now asserts the clock stays on the game
position. Specs updated in `clock_synchronization.md` and
`lichess_streaming_behavior.md`.

### The clock must use the event's own time, not arrival time (2026-12-10, 22:10 session)

The user rejected anchoring the broadcast countdown on when the PGN update arrived.
The primary clock event is the round-detail payload, and it carries the server's
own timing:

| Field | Observed behaviour |
| --- | --- |
| `players[*].clock` (centiseconds) | The post-move remaining time; unchanged while the side to move thinks (White 2,633,000 ms, Black 2,060,000 ms) |
| `thinkTime` | The side-to-move's elapsed thinking time in seconds; advanced 27 → 33 → 39 → 44 → 49 → 55 over 28 s while the clocks and position stayed fixed |
| `lastMove` | The move the payload describes, used to reject a stale response |

So the live remaining time is `clock - thinkTime`, and the app now refreshes the
round-detail payload about every 15 s while a watched round has a live game. The
PGN annotation stays the anchor on each move, and a detail payload whose last move
is older than the confirmed position is ignored so it cannot roll the clock back.

Verified live in-process against round `S4C6oJ1k` while the game was at 55 plies,
Black to move, with `thinkTime=281`: applying the real round-detail payload moved
White from 2,633,000 ms to 2,352,000 ms, exactly `clock - thinkTime`, and five
seconds later the local reading was 2,347,000 ms; Black stayed at 2,060,000 ms.

Tests: `test_round_detail_think_time_anchors_the_live_clock` and
`test_a_stale_round_detail_summary_does_not_roll_the_clock_back` in
`test_broadcast_round_session.py`; the summary model gained `last_move` and a typed
`think_time_seconds`, with the persistent-store round-trip updated. `1936 passed,
7 skipped`, Ruff clean, architecture check passed, package rebuilt (3,693,746 bytes) and validated.

### Broadcast clock and move recovery follow-up

An NVDA 2026.3.1 test opened the newly packaged watcher from an isolated
extraction. With the stream deliberately quiet, the round-detail endpoint
reported that the real game had advanced. The session recovered from confirmed
ply 58 to 59 using Lichess's round PGN. The label switched to Black's countdown
and read White 31:41 / Black 26:08, then White 31:41 / Black 26:06. A separate
native keyboard test used Shift+A to pin a reviewed ply, verified that an
incoming confirmed move advanced the source while the label stayed historical,
and used Home to resume following at the latest ply.

The packaged build was tested inside the running NVDA process. The installed
add-on was not replaced. The navigation run did not verify synthesized audio.
The full suite passed with 1,943 tests and 7 skips. Ruff, architecture, SCons,
and archive validation passed. Pyright reported the same seven pre-existing
errors in `application/engine_manager.py` on the branch and its unchanged base.

### Returning from a spectator engine line

The NVDA log recorded Alt+1 at 22:38:59, followed by a connected broadcast
dialog displaying a temporary engine variation. A read-only bridge snapshot
later showed that both the round session and watcher had confirmed ply 68.
The regression was reproduced when leaving a preview after an incoming move.
The old preview root overrode the advanced cursor. The fix releases the preview
position and reconciles to the game cursor, including the current Analyze branch.

In NVDA 2026.3.1, the updated package was exercised in a separate viewer with
a fixture engine line and confirmed move snapshots. Alt+1 and Ctrl+Page Down
opened and advanced the line. Escape returned to the confirmed third ply, and
the next snapshot advanced the board to the fourth ply with keyboard focus
remaining on the board. The installed add-on was left in place. The full suite
passed with 1,948 tests and 7 skips. Ruff, architecture checks, the build, and
package validation passed.

## 6. Not verified (explicit gaps)
1. **Installed NVDA acceptance has not been re-run on the Phase 3 build**
   (live NVDA 2026.3.1 was running without authorization to reinstall or restart):
   while 1,936 pure-Python/integration/subprocess tests pass, interactive NVDA
   focus/speech, My Games live wx keyset browsing, Escape from live silent
   broadcasts, add-on reload, and quit/restart must be validated inside NVDA.
2. **The `ucrtbase.dll 0xc0000409` abort (`0xa527e`) remains an open release
   blocker until verified in installed NVDA.** Windows Application Event Logs
   on the machine recorded `ucrtbase.dll 0xc0000409` events on `nvda.exe`
   `2026.3.1.58288` through 16:35:26 on the prior build; six Phase 3
   subprocess isolation scenarios (including deferred redb and 5x reloads) exit
   0 cleanly (`CLEAN=True`), and `process_isolation_assessment.md` documents the
   Option C helper-process trigger if exit aborts persist in installed NVDA.
3. **Retained synchronous compatibility fallbacks**: `LichessApiGateway`,
   `LichessClient`, `BroadcastRoundStreamService`, `SpectatorStreamService`,
   `LichessAccountEventService`, and `ThreadBroadcastExecutor` remain tested for
   runtime-less compositions/tests; sync gateways share `RateLimitAuthority`
   with `AsyncLichessApiGateway` whenever constructed via `LichessPlatform`.

## 7. How to reproduce

```powershell
python -m pytest
python -m ruff check addon/globalPlugins/accessibleLichess tests scripts
python -m pyright addon/globalPlugins/accessibleLichess
python scripts/check_architecture.py
python scripts/check_nvda_runtime_compatibility.py
python scripts/vendor_async_dependencies.py
python scripts/vendor_dependencies.py
scons
python scripts/validate_addon_package.py
python scripts/benchmark_async_runtime.py
```

Inside NVDA: open Tools → Python console and run the one-liner in
`docs/nvda_runtime_compatibility.md` §3.
