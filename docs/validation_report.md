# Validation report — asynchronous migration

This is the reproducible record of what has been checked for the structured
concurrency work, and — just as importantly — what has **not**. It is updated as
the migration proceeds; numbers below are from the latest run in this repository
on Windows 11 (`feat/redb-persistent-storage`).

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
| `python -m pytest` | **1805 passed, 6 skipped** (3 skipped are opt-in live network tests) |
| `$env:CHESSBEACON_LIVE_LICHESS_TESTS="1"; python -m pytest tests/integration/test_async_lichess_live.py` | **3 passed** against lichess.org over TLS |
| `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` | clean |
| `python -m pyright <new async modules>` | 0 errors, 0 warnings |
| `python -m pyright addon/globalPlugins/accessibleLichess` | 217 errors — pre-existing baseline, dominated by NVDA/wx modules unresolvable outside NVDA; the same count on the parent commit in a clean worktree, so this change adds none (see §4) |
| `python scripts/check_architecture.py` | passed |
| `python scripts/check_nvda_runtime_compatibility.py` | passed (native extension x86_64, no missing DLLs, no missing imports, asyncio modules present, vendored async packages present in tree and archive) |
| `python scripts/vendor_async_dependencies.py` | verified anyio 4.16.0, h11 0.16.0, httpcore 1.0.9, httpx 0.29.0, sniffio 1.3.1 (121 files, 1160 KiB) |
| `python scripts/vendor_dependencies.py` | verified redb 0.6.0, pytz 2026.6 (11 files) |
| `scons` | built `accessibleLichess-0.1.0.nvda-addon` (3.43 MB) |
| `python scripts/validate_addon_package.py` | validated archive |
| `python scripts/benchmark_async_runtime.py` | see §3 |
| `python scripts/nvda_asyncio_probe.py` | passed outside NVDA; passed **inside** NVDA via the Python console (see §5) |
| `python scripts/nvda_runtime_probe.py` | passed outside NVDA (`ok: true`): owned loop, `TaskGroup`, a blocking-context call on its own thread, HTTPX loopback 200, an NDJSON stream, 0.49 ms silent-stream cancel, clean shutdown with 0 survivors and no thread left. **Not yet run inside NVDA** — the bridge in this session exposes no code execution and the add-on was not reinstalled; the one-line console command is in `docs/nvda_runtime_compatibility.md` |

## 3. Benchmark (system Python 3.13.17)

| Metric | Value |
| --- | --- |
| Runtime start | 1.7 ms, 1 loop thread |
| Dispatch latency (100 tasks) | p50 0.04 ms, p95 0.16 ms, max 0.33 ms |
| Native call through the owned database context (100 calls) | p50 0.034 ms, p95 0.059 ms, max 0.131 ms |
| Close the database context (drain + thread exit) | 0.16 ms |
| Broadcast round details / PGN / search through the coroutine client (5 runs each) | p50 2.28 / 2.60 / 2.25 ms |
| Browser round load, submit → completion | p50 2.18 ms uncached, 0.09 ms from cache |
| 200 concurrent 5 ms tasks | 16.7 ms |
| Loopback HTTP request | p50 1.6 ms, p95 4.3 ms |
| Silent-stream cancellation | p50 0.54 ms, max 0.85 ms |
| Arena index refresh through the discovery service | p50 1.45 ms, max 6.65 ms |
| Quiet Arena games stream cancelled through the service | p50 0.71 ms, max 0.92 ms |
| Scheduled finite request through the coroutine gateway | p50 1.21 ms, p95 6.56 ms |
| PGN export through `GameExportRepository.fetch_pgn_async` (download + PGN parse + store write on the owned database context) | p50 1.6 ms, max 5.9 ms |
| Broadcast index refresh to the published snapshot | p50 1.4 ms, max 1.6 ms |
| Ten identical concurrent reads through the gateway | 1 wire request, 9 deduplicated |
| Shutdown with 4 live tasks | 0.77 ms, clean, 0 survivors |
| Threads before / after | 1 / 1 |
| RSS growth (imports + loop) | ~9.4 MB |
| Package size | 3.43 MB (vendored async stack ≈ +0.18 MB compressed) |

Not measured yet: main-menu latency and cached-activity latency inside NVDA,
CPU usage over a long session, stream-event delivery latency with real Lichess
traffic. Those require the installed build.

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
| Full suite | 1805 passed, 6 skipped |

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

## 6. Not verified (explicit gaps)

1. **Installed NVDA acceptance has only been partially observed** (see above):
   the installed build runs, but the interactive checklist — broadcasts, a live
   round, the original Escape sequence, silent-stream cancellation, activity
   switching, Arena discovery, engine cancellation, sign-out, add-on reload,
   quit and restart — has not been exercised, and a crash still occurs at the
   install/disable transition (`wxmsw32u_core 0xc000041d`, 4 s after the payload
   is written).
2. **The `ucrtbase.dll 0xc0000409` abort is unresolved.** It has not been
   reproduced during the probes and has not been shown to be fixed. No claim of
   resolution is made anywhere in this repository.
3. **UI responsiveness under real use is unmeasured** (menu latency, cached
   activity latency, long-session CPU/memory).
4. **Pyright is not clean overall** (210 pre-existing errors); only the new
   modules are clean.
5. **`queue.Queue.shutdown()`** is present in NVDA and documented in the runtime compatibility report, but the retirement pool deliberately uses explicit sentinels (see that document); no worker currently uses `Queue.shutdown()`.
6. **Remaining blocking readers**: the account-event service, the game and
   spectator stream services and the broadcast round stream all still have a
   thread implementation, used only when the platform has no runtime; the thread
   gateway and its remaining call sites (`GameExportRepository`,
   `BroadcastRepository`, the account service and the sync service) are still
   synchronous. The raw-thread budget in `scripts/check_architecture.py` records
   exactly how many threads remain.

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
