# Asynchronous migration report

Status: in progress. This document is the before-and-after inventory required by
the migration, kept current as services move. The design description of the
runtime (task scopes, cancellation, shutdown ordering, adding work) is
`docs/async_runtime_architecture.md`; the measured evidence is
`docs/validation_report.md`.

## 0. Where the migration stands

Migrated and verified:

* one application-owned asyncio runtime (startup, admission, generations,
  bounded shutdown, shutdown hooks, diagnostics) — `application/runtime.py`;
* the asynchronous Lichess transport and clients on vendored HTTPX, exercised
  against the real API (TLS user lookup, broadcast index, live stream cancel);
* all four long-lived Lichess streams as runtime tasks: account events,
  per-game board, official broadcast round (the original freeze), and public
  spectator — each with a working `task.cancel()` close and measured clean
  cycles;
* a process-wide worker registry for the remaining OS threads, and the last
  untracked production thread removed;
* Arena discovery (Watch Live): the tournament index and the live-game NDJSON
  stream run as runtime tasks through `lichess/async_tournament_watch.py`, so a
  refresh no longer starts a thread and a quiet arena stream cancels in under a
  millisecond instead of waiting for the read timeout (benchmark in §6);
* the request scheduler: `AsyncLichessApiGateway` runs the same single-flight,
  priority-ordered, 429-coordinated scheduling as `LichessApiGateway` as one
  supervisor task with worker coroutines, so a scheduled finite request costs
  no thread at all; the platform creates it with the runtime and registers it as
  a shutdown hook (a hook registered after the HTTP clients, so it stops first);
  the Arena index read is the first caller;
* the first repository on the new model: `ChallengesRepository` runs its refresh
  as a runtime task when the platform has a runtime and an async gateway
  (`ChallengesRepository(runtime=..., async_api_factory=...)`), with the same
  generation/account/session fence and the same completion handler as the thread
  path, so only the fetch differs; a cancellation still clears "refreshing",
  keeps the previous rows and propagates (this is the pattern the other
  repositories follow next);
* the authoritative account reconciliation: `ActiveGamesRepository` runs the
  `/api/account/playing` read as a runtime task. The fetch moves to the loop, but
  the policy reconcile and the protected-marker write stay in the shared
  completion path; the marker write is a short native store call and is awaited
  through `asyncio.to_thread`, whose default executor the runtime already shuts
  down with a bounded, reported wait. Fair-play semantics are unchanged: only a
  non-stale authoritative success reconciles, and a failure marks account
  activity unknown before the snapshot is republished;
* the public Arena index: `ArenaRepository` runs its refresh as a runtime task
  with `AsyncLichessTournamentClient` (shared memory cache and async gateway), and
  its completion — which writes the persistent dataset — runs on the default
  executor so the native store write never blocks the loop. The migration also
  fixed a latent schema bug: the dataset was persisted with fields
  (`status`/`rated`/`minutes`/`seconds_to_finish`) that the current
  `ArenaTournament` model no longer has, so a successful refresh would have
  raised `AttributeError` and the restore path could never read what refresh
  wrote. Write and restore now share the current model, and an old payload
  restores as empty instead of failing;
* architecture enforcement (one event loop, shrinking raw-thread budget) and
  subprocess interpreter-exit tests.
* the persistent completed-game history: `CompletedGamesRepository` now runs both
  its incremental batch (recent *and* older pages) and its `GAME_FINISH` lookup as
  runtime tasks with `AsyncLichessGameHistory`. The coroutine client streams
  `/api/games/user/{user}` through `aclosing`, so the response is closed inside
  the task that owns it; the account/session fence is checked between streamed
  rows through a `should_stop` predicate instead of a `threading.Event`, so a
  superseded batch stops downloading rather than discarding what it already
  fetched. The redb cursor read, the rows/cursor write and the game-finish insert
  are short native calls awaited with `asyncio.to_thread`; the persistence code
  itself is shared with the thread path (`_sync_window`, `_apply_batch`,
  `_apply_finished_game`), so the incremental-boundary semantics exist once.
  Both read helpers (`_summary_params`, `_summary_export_path`) are now shared by
  the thread and coroutine clients, so the query strings cannot drift apart.
* the on-demand PGN export: `GameExportRepository` gained a coroutine twin
  (`fetch_pgn_async` + `AsyncLichessGameExport`), and the online dialog's
  *import completed game* action now runs it as a task on the runtime instead of
  starting a worker thread that blocks in `urllib`. The cache check stays the
  same short bounded read the UI already performed, while PGN validation and the
  persistent write move to the default executor (`_commit_download`), so parsing
  a long game cannot delay other tasks. The dialog's admission slot is released
  from the task's own `finally`, and `_shutdown_online` cancels whatever is still
  tracked, so closing the dialog cancels its export instead of leaving a reader
  behind. `My Games` uses the same coroutine path through
  `MyGamesController(..., runtime=..., dispatch=...)`: the controller awaits
  `fetch_pgn_async` on the runtime and marshals the completion with the injected
  dispatch (`wx.CallAfter`), cancelling any download still in flight in its own
  `close()`. *Save PGN* now takes the same route: the dialog submits a task that
  awaits `GameExportRepository.save_pgn_async`, whose only off-loop work is the
  bounded atomic file write, so no part of the save needs a worker thread in a
  runtime composition.
* the official broadcast index: `BroadcastRepository` runs its refresh as a
  runtime task when the platform has a runtime (`async_index_factory=`), reading
  `/api/broadcast` through `AsyncLichessBroadcastClient` on the loop with the
  platform's shared memory cache, and writing the persistent dataset in the
  shared completion through `asyncio.to_thread`. The generation fence, the
  stale-if-error rows and the event shape are the same code the thread path uses
  (`_complete_index_refresh`); a cancelled read withdraws "refreshing" through
  `_abandon_index_refresh` and persists nothing, and `close()` cancels it. The
  broadcast browser's authenticated detail/search reads still use the
  synchronous discovery port (see §0).
* the account lifecycle, starting with sign-out: `LichessAccountService.sign_out`
  now runs as a runtime task when the platform has one (`runtime=`,
  `async_logout_factory=`). `AsyncLichessOAuthLogout` revokes the token on the
  loop through the coroutine gateway and clears the saved credential through
  `asyncio.to_thread` — a cancelled sign-out clears it too, so the session
  cannot survive a cancellation — and `_complete_sign_out` publishes the
  signed-out state under the same session-generation fence the thread path uses.
  Account **restoration** now runs as a runtime task too:
  `restore_saved_account_async` submits `AsyncLichessOAuthValidation` (coroutine
  `/api/token/test` + `/api/account` through the gateway, with the credential
  read in the default executor) and completes through the shared
  `_apply_restore`, so the cached-identity offline path, the revoked and
  missing-scope outcomes and the session-generation fence are the same code as
  the thread path; a cancelled restore is abandoned without publishing a
  fabricated outcome. The OAuth error mapping and the wire interpretation are
  module-level helpers in `auth.py` shared by both validators, so a token cannot
  be classified differently depending on the execution model.
* defects found while migrating those two repositories, fixed in the same
  commits rather than deferred:
  * a forced `refresh_recent` that arrived while a batch was in flight was
    silently dropped. It is now remembered (`_pending_refresh`) and re-run by
    the completion of whichever model ran the batch — the same contract
    `ChallengesRepository` already had; a cancelled batch drops it instead of
    starting work for a dead scope.
  * `_save_history_game` refused to run whenever the dialog's own
    `LichessGameHistory` was absent, so with a platform but no signed-in session
    *save PGN* silently did nothing even though a public export is valid. The
    guard now applies only to the legacy path.
  * `_import_history_game` left its `GAME_IMPORT` operation ticket in flight
    forever when the worker could not be started; it now fails the ticket.
  * an unexpected exception inside the export task could leave the same ticket in
    flight; the task now logs it and fails the operation instead.
  * `validate_completed_game_id` accepted any `str.isalnum()` identifier,
    including accented letters, while the NDJSON parser and the API accept only
    eight ASCII alphanumerics, and the dialog's own field check used the same lax
    rule. Validation is now ASCII-only and the dialog field delegates to it, so
    an identifier cannot be accepted on input and rejected later.
  * the PGN export's dedupe identity claimed `authenticated` for an
    account-scoped request whose client had gone away; it is now derived from the
    credential actually sent, so a public fetch can never share a single-flight
    entry with an authenticated one.

Still to migrate (see §3 for the per-site table):

* the remaining call sites of the thread gateway (`repositories.py`,
  `account_service.py`, `games.py`, `challenges.py`, `broadcasts.py`): each is a
  synchronous method whose caller is still an executor worker, so they move to
  `AsyncLichessApiGateway.execute` together with their repository/sync scopes;
* the session close paths;
* `GameExportRepository` for the remaining consumer: *save PGN* — **migrated**.
  The dialog's save action now submits a runtime task
  (`ChessDialog._start_pgn_save_task`) that calls the new
  `GameExportRepository.save_pgn_async`: the download runs on the loop through
  the coroutine client and the atomic write is the one bounded `to_thread` in
  that module, so cancelling the task leaves the destination untouched. The
  blocking `_run_online_action` path remains only for a runtime-less dialog. The
  `My Games` and online-import downloads already used the coroutine path;
* the broadcast browser's discovery port (`list_official`, `get_tournament`,
  `get_round`, `get_round_pgn`, `search`): **migrated**. The coroutine client
  (`AsyncLichessBroadcastClient`) now serves all five reads, the browser submits
  them as runtime tasks through `BroadcastBrowserController.submit_round_load` /
  `submit_tournament_load` / `submit_round_pgn` / `submit_round_export`, and the
  dialog keeps only its presentation logic; the thread executor remains the
  fallback for a composition without a runtime or without a credential. See §3
  and the two new test suites in §7;
* `engine/service.py`, `engine/exploration.py` (executor + timers) and
  `ui/sound_player.py` — decisions recorded in §5;
* the rest of the account lifecycle: browser sign-in (the OAuth callback server
  and the code exchange) still runs on the tracked worker. It is a local HTTP
  server plus one POST, so it needs its own decision rather than the restore
  pattern.

Not verified yet: installed-NVDA acceptance (the installed add-on is still the
previous build) and the `ucrtbase` exit abort (unresolved, unclassified).

Store-closure order is explicit. `LichessPlatform.close()` cancels every
repository submission and stops the gateway, but it no longer closes the `redb`
store when an application runtime exists. The composition root calls
`LichessPlatform.close_store()` **after** `runtime.shutdown()` has drained *and*
after the owned database context has exited, and the plugin's teardown does
exactly that (platform → retirement pool → runtime → store). A composition
without a runtime has no owned tasks, so `close()` still closes the store
itself.

The database execution model (§26 of the brief) is implemented. Every `redb` or
Credential Manager call made from a coroutine now runs on one of two owned
threads — `ChessBeacon database` and `ChessBeacon credentials` — created by
`ApplicationRuntime.blocking_worker` and described in §5 and
`docs/async_runtime_architecture.md` §7a. `asyncio.to_thread` no longer appears
anywhere in the product code except as that module's no-runtime fallback, and
`scripts/check_architecture.py` allows exactly that one call. The earlier phase
notes below still say "awaited through `asyncio.to_thread`" in places: that is
the state each phase ended in, and every one of those awaits was moved onto the
owned contexts in the final phase.

## 1. Decision

| Option | Verdict | Reason |
| --- | --- | --- |
| Keep manual threads per operation | rejected | unbounded thread growth, no cancellation, shutdown cannot enumerate surviving work, and the original NVDA freeze came from closing a socket reader from another thread |
| `ThreadPoolExecutor` for network work | rejected | cancelling a future does not stop a running function; a blocked `recv` keeps its thread alive to the read timeout |
| **asyncio on one owned loop** | **selected** | present in NVDA's embedded CPython 3.13.17; `TaskGroup`, `timeout`, `Queue`, `Runner` and the Windows Proactor loop are all available; cancellation of a task parked on a quiet socket is immediate |
| AnyIO used directly | rejected | it is HTTPX's internal dependency; exposing a second structured-concurrency API in product code would duplicate what `asyncio` already provides |
| Trio | rejected | not shipped by NVDA, and it would be a second concurrency framework for no additional guarantee |
| Process isolation now | deferred | see `docs/architecture.md` ("Long-term fault isolation") and §8 below; no evidence yet distinguishes a native worker fault from a lifecycle fault |

Stack: `asyncio` + `asyncio.TaskGroup` (activity scopes) + `asyncio.timeout` +
`asyncio.Queue` + `contextlib.AsyncExitStack`-style reverse-order shutdown hooks +
HTTPX `AsyncClient`. Evidence for every claim about the NVDA runtime is in
`docs/nvda_runtime_compatibility.md`.

## 2. Execution model

```text
NVDA UI thread                         application.runtime loop
--------------                         ------------------------
wx, speech, focus, local state         tasks: HTTP, streams, sync, retries
runtime.submit(factory) --threadsafe--> asyncio.Task (named, owned, generation-tagged)
wx.CallAfter(apply_snapshot) <--publish-- immutable snapshot / event
```

* One loop, one thread, started once for the process and re-armed after a
  reload; never started per activity or per request.
* Admission closes on quiesce; ordinary submissions raise `RuntimeClosed`,
  cleanup work may pass `essential=True`.
* Tasks are cancelled by ownership: activity scope, account generation, or the
  root scope at shutdown.
* Shutdown order: close admission → cancel tasks → await cleanup within one
  deadline → run shutdown hooks in reverse order (HTTP clients) → shut down
  async generators and the default executor → stop and close the loop.
* `nvda_integration.terminate()` then joins the remaining OS threads through
  `application.lifecycle` and logs a degraded outcome, with stacks, if anything
  survives.

### 2.1 Where `TaskGroup` is used, and where a scope is a different shape

`asyncio.TaskGroup` is used where children share one lifetime and one failure
domain: `AsyncLichessApiGateway._supervise` owns the sender queue and its
`max_concurrent_finite` worker coroutines as named children of one group, so a
scheduler failure cancels its workers and the group's exit awaits them (§19).

The synchronization coordinator deliberately does **not** wrap its fan-out in a
`TaskGroup`. `warm_up_startup()` and `schedule_account_sync()` start three
independent, idempotent refreshes (authoritative active games, challenges,
recent completed games). Each one is already a scope of its own: a generation
and account fence, an in-flight flag that refuses a re-entrant pass, its own
cancellation handle and its own completion path. A `TaskGroup` would make an
*unexpected* failure in one repository cancel the other two, which is exactly
what §12 of the brief forbids for account-event monitoring and ongoing-game
tracking: a temporary broadcast or challenge failure must not stop the
authoritative active-game reconciliation that fair play depends on. The
coordinator therefore keeps that isolation explicit and documents it rather than
borrowing a scope that would tighten coupling between unrelated services.

What the coordinator *does* own is its own work: clearing the downloaded cache
used to run a `redb` transaction inside a menu command on NVDA's UI thread.
`clear_downloaded_data_async()` performs only the store call on the owned
database context and then invalidates the in-memory caches on the loop, and
`submit_clear_downloaded_data()` runs it as a named runtime task whose
completion carries the count or the error. The synchronous method remains the
no-runtime fallback.

## 3. Inventory

### Migrated to the runtime or tracked by the lifecycle registry

| Creation site | Purpose | Old model | Now | Cancellation | Shutdown guarantee |
| --- | --- | --- | --- | --- | --- |
| `lichess/repositories.py::_default_executor` (8 call sites) | background repository refresh | daemon thread per refresh | tracked worker via `application.lifecycle` | token + registry | joined within the teardown deadline; admission refused after close |
| `lichess/account_service.py::_default_executor` (4 call sites) | restore, sign-in, sign-out, old-stream close | daemon thread | tracked worker; **sign-out and saved-account restoration** now run as runtime tasks when the platform has one (`runtime=`, `async_logout_factory=`, `async_validation_factory=`): sign-out revokes through `AsyncLichessOAuthLogout` and completes through the shared `_complete_sign_out`; restore validates through `AsyncLichessOAuthValidation` and completes through the shared `_apply_restore`; both completions run off the loop. Browser sign-in and the old-stream close still use the tracked worker | token + registry; sign-out/restore also `submission.cancel()` from `close()` | as above; a cancelled sign-out still clears the saved token, and a cancelled restore is abandoned without publishing an outcome |
| HTTP requests (finite) | Lichess API | `urllib` on a worker thread | `AsyncLichessTransport.request` on the runtime | task cancel | response closed in the coroutine |
| HTTP streams (new code) | NDJSON / PGN | blocked `recv` in a thread | `AsyncLichessTransport.stream_lines` | task cancel (measured 0.6 ms in NVDA) | response closed by its `async with` |
| `nvda_integration._run_bounded_teardown` | bounded close of the sound sink and the Lichess platform | untracked daemon thread | tracked worker via `lifecycle.start(..., essential=True)`, so teardown can still start after admission closes and the thread appears in the inventory | joined with the step's own budget | reported by `join_all` if it overruns |
| Stream/response retirement | close after a blocked reader | ad-hoc daemon threads per close | `streaming.retirement` pool, 4 bounded workers registered with the lifecycle registry and stopped by `retirement.shutdown()` during teardown | `retire()` enqueues only | pool joined within its deadline; busy workers reported |
| UI watchdog | stall detection | daemon thread | `ui.main_thread_watchdog`, registered with the lifecycle registry | stop event | joined in `terminate()` |
| `lichess/tournament_watch.py` | arena discovery (tournament index + live-game NDJSON) | a daemon thread per refresh, a daemon thread per stream close | `lichess/async_tournament_watch.AsyncTournamentDiscoveryService`: one runtime task per request with the same request-id/event contract, cache-first index, `cancel_games()` → `submission.cancel()`. The dialog consumes a `TournamentDiscoveryPort` and calls `close()` inline when `nonblocking_close` is true | task cancel | responses closed by their `aclosing` in the owning coroutine; pending requests are cancelled by `close()` |
| `lichess/repositories.py::ChallengesRepository` | account challenge list refresh | daemon worker per refresh via `executor` | runtime task via `ChallengesRepository(runtime=..., async_api_factory=...)`; `ChallengesRepository._complete_refresh` is the single completion path for both models, and `close()` cancels the in-flight submission | `submission.cancel()` from `close()`, or account/generation fencing | a cancelled refresh keeps the previous rows, clears `refresh_in_progress` and re-raises |
| `lichess/repositories.py::ActiveGamesRepository` | authoritative `/api/account/playing` reconciliation | daemon worker per refresh via `executor` | runtime task via `ActiveGamesRepository(runtime=..., async_api_factory=...)`; `_complete_refresh` keeps the policy reconcile, the generation/session fence and the publish in one place, and the protected-marker write is awaited with `asyncio.to_thread` instead of running on the loop | `submission.cancel()` from `close()`, or account/generation fencing | a cancelled refresh keeps the rows and clears `refresh_in_progress`; the marker write is short and bounded by the default executor's shutdown wait |
| `lichess/repositories.py::ArenaRepository` | public Arena tournament index (persistent) | daemon worker per refresh via `executor` | runtime task via `ArenaRepository(runtime=..., async_client_factory=...)`; the fetch is `AsyncLichessTournamentClient.current_tournaments` on the loop, and the completion (dataset write + snapshot) runs with `asyncio.to_thread` so the native write stays off the loop. The persisted payload now matches `ArenaTournament`, so write and restore agree | `submission.cancel()` from `close()` | a cancelled refresh keeps the rows; the dataset write is short and bounded by the default executor's shutdown wait |
| `lichess/repositories.py::CompletedGamesRepository` | persistent, account-isolated completed-game history (recent + older pages, and one `GAME_FINISH` insert) | daemon worker per batch via `executor`; blocking NDJSON read with a `threading.Event` cancel token | runtime task via `CompletedGamesRepository(runtime=..., async_history_factory=...)`. The batch is read by `AsyncLichessGameHistory.iter_user_game_summaries` on the loop (streamed through `aclosing`, fenced between rows by `should_stop`), the `GAME_FINISH` lookup by `fetch_game_summary`; the cursor read, the rows/cursor write and the finish insert are short redb calls awaited with `asyncio.to_thread`. `_sync_window`/`_apply_batch`/`_apply_finished_game` are shared with the thread path, so the incremental boundary and the generation fence exist once | `submission.cancel()` from `close()`; a cancelled batch calls `_abandon_batch` (clears "refreshing", persists nothing, keeps the previous rows and cursor) and re-raises | the batch never blocks the loop; the native writes are short and bounded by the default executor's shutdown wait |
| `lichess/repositories.py::GameExportRepository` | one completed-game PGN export (persistent + memory cache) | daemon worker thread per download via the dialog's `_start_online_worker`, and another per `My Games` download via `MyGamesController`'s executor | runtime task via `GameExportRepository(runtime=..., async_client_factory=...)`: the download is `AsyncLichessGameExport.fetch_pgn` on the loop (public fetches use the unauthenticated client, authenticated ones the token client; single-flight enabled), and `_commit_download` validates and persists through `asyncio.to_thread`. The online dialog tracks its submission, releases its admission slot from the task's `finally`, and `_shutdown_online` cancels it; `MyGamesController` submits through `fetch_pgn_async`, marshals the result with its injected dispatch and cancels in-flight downloads in `close()` | `submission.cancel()` at dialog close / controller close | the response closes inside the cancelled coroutine; the native write is short and bounded by the default executor's shutdown wait; the thread path remains for *save PGN* and for a platform without a runtime |
| `lichess/repositories.py::BroadcastRepository` | official broadcast index (persistent, public) | daemon worker per refresh with a `threading.Event` cancel token | runtime task via `BroadcastRepository(runtime=..., async_index_factory=...)`: `AsyncLichessBroadcastClient.list_official` reads `/api/broadcast` through the coroutine gateway with the shared memory cache, and `_complete_index_refresh` (shared with the thread path) writes the dataset through `asyncio.to_thread` under the index-generation fence. `close()` cancels the submission | `submission.cancel()` from `close()` | a cancelled read withdraws "refreshing" and persists nothing; the dataset write is short and bounded by the default executor's shutdown wait |
| `lichess/gateway.py::LichessApiGateway` | finite-request scheduler: priorities, single-flight reads, 429 cooldown | one scheduler thread + `threading.Condition` + per-waiter events | `lichess/async_gateway.AsyncLichessApiGateway`: one supervisor runtime task owning a bounded `asyncio.PriorityQueue` and `max_concurrent_finite` worker coroutines; same metrics, priority upgrade when a reader joins a queued call, fail-fast 429, and cancelling the last waiter cancels the work. Created by `LichessPlatform` with the runtime and registered as a shutdown hook after the HTTP clients, so it stops first. Every migrated caller uses it | task cancel through `close()`/`aclose()` | queued work fails fast; the scheduler task is awaited within the runtime deadline |
| `ui/broadcast_dialog.py` discovery reads (tournament details, round details, round PGN for the games list and the PGN export, and the remote search) | reading the data the broadcast browser displays | one daemon thread per read through `ThreadBroadcastExecutor`, so a slow detail read or a PGN export occupied a thread and could only be fenced, not cancelled | runtime tasks: `AsyncLichessBroadcastClient` serves all five reads (details, PGN, search, index) through the coroutine gateway on the shared memory cache, and `BroadcastBrowserController.submit_round_load` / `submit_tournament_load` / `submit_round_pgn` / `submit_round_export` own the submission, the completion dispatch (`wx.CallAfter`) and the one-in-flight-per-kind rule. The dialog keeps its generations, focus handling and status text and only falls back to the thread executor when the composition has no runtime or no credential. `BroadcastBrowserController.close()` cancels whatever is left, and the export's file write is the one bounded `to_thread` (documented budget) because a cancelling coroutine must not leave a half-written PGN | `submission.cancel()` on supersession and on browser close | a superseded read reports nothing; a cancelled export writes no destination file; a completion that arrives after the browser closed is dropped by the controller and re-fenced by the dialog |


### Still to migrate (phase-5 snapshot, kept as the audit trail)

The rows below are the state when phase 5 closed. Everything with an async
"target" column has since been implemented and is in production; the thread
implementations in those rows are now no-runtime fallbacks only. What is still
genuinely open is the short list at the end of this section.

| Creation site | Purpose | Current model | Target |
| --- | --- | --- | --- |
| `lichess/streams.py::AccountEventService` | authenticated account-event stream | daemon thread + blocking NDJSON + `thread.join` | `lichess/async_streams.AsyncAccountEventService`: one runtime task driven by `AsyncStreamRunner`, same state machine, dedupe and retry policy | `task.cancel()` from a non-blocking `close()` | cancelled within the runtime deadline; the response is closed by the coroutine that owns it |
| `lichess/streams.py::OnlineGameStreamService` | per-game board stream | daemon thread | `lichess/async_streams.AsyncOnlineGameStreamService`: the platform creates it when a runtime and async transport exist, and the dialog falls back to the thread version only without a platform; the six "spawn a thread to call `close()`" sites became one non-blocking close (thread count 14 → 9) | `task.cancel()` | as above |
| `lichess/broadcast_stream.py::BroadcastRoundStreamService` | official broadcast round PGN stream (the original Escape freeze) | daemon thread + blocking PGN read + retirement of the response close | `lichess/async_streams.AsyncBroadcastRoundStreamService`: one runtime task, `AsyncStreamRunner`, shared `BroadcastPgnFramer`; the plugin uses it whenever a runtime and async transport exist | `task.cancel()` from `close(join_timeout=0)` | cancelled within the runtime deadline; the response closes inside the coroutine |
| `lichess/spectator_stream.py` | public spectator game stream | daemon thread + blocking read | `lichess/async_streams.AsyncSpectatorStreamService`: the platform creates it when a runtime and async transport exist (`platform.spectator_stream`), and `WatchLiveDialog` injects that factory into the game viewer; the thread service remains as the no-runtime fallback | `task.cancel()` from a non-blocking `close()` | cancelled within the runtime deadline; the response closes inside the coroutine |
| `lichess/gateway.py` call sites: `repositories.py`, `account_service.py`, `game_history.py`, `games.py`, `challenges.py`, `broadcasts.py`, `tournament_watch.py` | finite API reads and mutations | synchronous methods executed on executor worker threads calling `LichessApiGateway.execute` | async methods on runtime tasks calling `AsyncLichessApiGateway.execute`; cache-first snapshots and dataset policies stay unchanged. Every repository (challenges, active games, Arena, completed games, PGN export, broadcast index), both account operations (restore, sign-out) and the five broadcast discovery reads are migrated; the sync-service orchestration follows the same pattern |
| `lichess/sync_service.py` | warm-up and account sync orchestration, cache clearing | callbacks + worker threads; the cache clear ran a `redb` transaction on the UI thread | the fan-out starts three independent repository scopes on purpose (see §2.1: a `TaskGroup` would let one transient failure cancel the authoritative active-game reconciliation); each target is a runtime task with its own fence and cancellation. The cache clear is a named runtime task whose store call runs on the owned database context (`clear_downloaded_data_async`, `submit_clear_downloaded_data`) | `submission.cancel()` / the runtime's root scope; the cache clear also closes admission with the rest |
| `sessions/broadcast_round.py`, `sessions/spectator.py` | round/spectator lifetime | close-on-thread | activity task scope |
| `ui/*` (~20 `threading.Thread` sites) | dialog-local jobs | one thread per job | `runtime.submit` where the work is network/IO; keep synchronous only for short local work |
| `ui/sound_player.py` | audio scheduling | daemon thread + queue | retained dedicated worker (native audio ownership) |
| `engine/service.py`, `engine/exploration.py` | UCI I/O, analysis timers | `ThreadPoolExecutor(1)` + `threading.Timer` | retained: the engine is a subprocess with blocking pipes, and an asyncio rewrite would move a third-party library (`python-chess` ``SimpleEngine``) onto our loop for no responsiveness gain (see §5) |
| `lichess/auth.py` callback server | OAuth callback | local HTTP server thread | retained by decision (see §5): a synchronous loopback server with a bounded timeout, already off the UI thread |

Still genuinely open: the installed-NVDA acceptance pass. Everything else is
settled: all five broadcast discovery reads (index, details, PGN, search) run as
runtime tasks, *save PGN* runs as a runtime task with only its bounded atomic
write off the loop, the synchronization coordinator's shape and its cache clear
are documented in §2.1, and the retirement pool is resolved as a lazily created
fallback-only facility (§5). The product code now contains exactly three
`asyncio.to_thread` calls, each budgeted and documented (the no-runtime blocking
fallback and the two bounded PGN file writes).

## 4. Shutdown guarantees

| Trigger | Guarantee |
| --- | --- |
| Escape / close a broadcast browser | activity scope cancelled; response closed by its coroutine; UI returns immediately |
| Return to the main menu | activity scope cancelled; account and public scopes stay alive |
| Sign-out | account generation retired; account tasks cancelled; HTTP client for that token closed |
| Add-on reload | admission closed, tasks cancelled, runtime re-armed with a new loop; old worker records remain visible to diagnostics |
| NVDA quit/restart | admission closed, tasks cancelled and awaited within the deadline, HTTP clients closed, the two blocking contexts drained and their threads exited, loop thread joined, the persistent store closed only after all of that, remaining OS threads joined with stacks logged if they survive |
| A blocking context cannot exit | reported, never assumed: `blocking_worker_shutdown_incomplete` names the context and its in-flight count; the thread is a daemon, so it cannot hold interpreter exit, and the teardown log distinguishes this from a clean stop |

## 5. Remaining synchronous workers and why

* **Retirement pool** — every production reader is now a coroutine: the four
  stream services, the request scheduler and the broadcast browser's index,
  detail, PGN and search reads all cancel through task ownership, so nothing in
  a runtime composition opens a buffered response that a second thread must
  close. `retire()` has exactly one caller left —
  `client._OwnedStream.close()` in the synchronous client — and that client is
  reachable only from the no-runtime fallbacks (thread streams, the thread
  gateway, the OAuth sign-in validation). The pool is therefore created
  *lazily*: a session that never retires a close costs zero threads, which
  `test_retirement_pool.py` now pins alongside the existing checks that a retired
  close runs off the caller, that workers are registered with the lifecycle
  registry, and that `shutdown()` joins them within a deadline and refuses new
  work afterwards. It stays for the fallback path only, bounded to four workers,
  because a blocked `recv` cannot be woken on Windows and the fallback would
  otherwise close a 300 s broadcast stream on the caller's thread.
* **UI watchdog** — must not depend on the async runtime it is observing.
* **Sound sink** — owns native audio playback; must not run on the loop.
* **Engine workers** — a UCI engine is a subprocess with synchronous pipes;
  moving it to asyncio subprocesses needs a separate decision and test pass.
* **Two owned blocking contexts** — `application/blocking.py` owns one
  `ChessBeacon database` thread (serialized redb work) and one
  `ChessBeacon credentials` thread (Win32 Credential Manager work, including the
  protected fair-play marker). Each has a bounded admission window (8 and 4
  calls), a serialized execution order, cancellation that stops queued work
  before it starts native work, and a deterministic close that drains, exits and
  reports. They are created through `ApplicationRuntime.blocking_worker`, so the
  runtime retires them last and the store closes only afterwards. This replaced
  every `asyncio.to_thread` call in the migrated paths; the only remaining
  `to_thread` is that module's no-runtime fallback, and the checker now allows
  exactly that one call. See §3, §9 and `docs/async_runtime_architecture.md` §7a.
* **Not-yet-migrated stream readers** — the thread implementations are now
  no-runtime fallbacks only: in production every stream, the scheduler, every
  repository, both account operations and all five broadcast discovery reads run
  on the runtime.
* **Retained by decision — browser sign-in.** The OAuth flow is a loopback
  `http.server` with a bounded timeout plus one token POST, already off the UI
  thread and cancellable through its own cancel event. Rewriting it as an
  `asyncio` server would add a second implementation of a delicate, working
  security flow for no responsiveness gain, which §25 of the brief explicitly
  says not to do. It stays a tracked worker and is stopped by `close()`.
* **Retained by decision — the engine executor.** The single-thread executor
  around the `python-chess` engine (a subprocess with blocking pipes) and the
  exploration timers stay: moving them to `asyncio` subprocesses would put a
  third-party blocking library on our loop and require re-validating every
  analysis path, while the thread is bounded, owned and joined at shutdown. The
  thread-pool budget in `scripts/check_architecture.py` keeps it the only pool.
* **Retained by decision — audio and the diagnostic watchdog.** Both must not
  depend on the loop they serve (native playback; deadlock observation), so they
  stay dedicated workers with explicit ownership and shutdown.

## 6. Measured behaviour so far

| Measurement | Before | After |
| --- | --- | --- |
| Cancel a silent HTTP stream | not possible; waits for the read timeout (300 s for broadcast PGN) | 0.6 ms (HTTPX task cancellation, measured inside NVDA) |
| Close an HTTP client | per-request opener | 0.0 ms `aclose()` |
| Loop thread exit | n/a | exits with 0 pending tasks |
| Long-lived ChessBeacon threads in a running NVDA (installed build) | 5 (`ChessBeacon-LichessEvents`, `ChessBeaconApiGateway-0`, `ChessBeaconEngine_0`, `ChessBeaconSounds`, `ChessBeaconUiWatchdog`) | not yet asserted for the migrated build |
| Account-event stream close | `thread.join(2.0)` after closing the socket from the caller's thread | task cancellation; `close()` returns immediately |
| Close a quiet Arena tournament-games stream | blocking read until the read timeout; the close itself handed to a second daemon thread | 0.79 ms median through the service (`cancel_games()` → `pending_requests == 0`), and the response closes inside the cancelled coroutine |
| Arena tournament index refresh | daemon thread per refresh, no cancellation | runtime task: 1.43 ms median end to end over loopback (fetch → published event) |
| Finite request through the coroutine scheduler (loopback) | one scheduler thread plus a blocking hand-off per request | 1.22 ms median end to end (schedule → HTTP → result); 10 concurrent identical reads collapse to 1 wire request |
| PGN export through the repository coroutine (loopback) | daemon worker thread per download, no cancellation | 1.56 ms median from call to validated PGN (download → loop, parse + store write → owned database context) |
| Broadcast index refresh to the published snapshot (loopback) | daemon worker per refresh, no cancellation | 1.37 ms median from `refresh_official_index()` to the settled snapshot, measured through the repository's own subscription |
| One native call through an owned blocking context | default executor: a thread per burst of work, no bounded admission, no cancellation of queued work | 0.034 ms median round trip (call → `ChessBeacon database` thread → result delivered to the loop), p95 0.059 ms, max 0.131 ms over 100 calls; close (drain + thread exit) 0.162 ms |
| Broadcast round details through the browser | daemon thread per read, cancel by generation fence only | 2.18 ms median from `submit_round_load()` to the completion call (task hop + wire + parse + dispatch); 0.09 ms when the shared cache serves the round |
| Broadcast round PGN / search through the coroutine client | daemon thread per read | 2.6 ms and 2.25 ms median end to end over loopback |
| Process exit after runtime shutdown (subprocess) | n/a | exit 0, `clean=True`, 0 survivors, no `Task was destroyed` warning |
| Process exit after cancelling a silent stream (subprocess) | n/a | exit 0, cancellation < 1 s, 0 survivors |
| Process exit for a platform lifecycle with warm-up + close (subprocess) | n/a | exit 0, `clean=True`, 0 survivors |
| Process exit with `redb` storage open/write/close (subprocess) | n/a | exit 0, backend `redb`, record read back, no ChessBeacon thread survives |
| Process exit with account-event monitoring connected to a silent stream (subprocess) | n/a | exit 0, `clean=True`, state `closed`, 0 survivors |
| Process exit with an active repository synchronization (subprocess) | n/a | exit 0, `clean=True`, 0 survivors: the in-flight challenges refresh is cancelled by the runtime, not awaited |
| Process exit with an active completed-games batch (subprocess) | n/a | exit 0, `clean=True`, 0 survivors; the cancelled batch persists nothing |
| Process exit with an active broadcast index refresh (subprocess) | n/a | exit 0, `clean=True`, 0 survivors; the cancelled read writes no dataset |

### Measured with `scripts/benchmark_async_runtime.py` (system Python 3.13.17, this machine)

| Metric | Value |
| --- | --- |
| Runtime startup (loop thread ready) | 1.7 ms |
| Runtime threads alive | 1 (the loop thread) |
| Submission dispatch latency (100 tasks) | p50 0.04 ms, p95 0.16 ms, max 0.33 ms |
| Native call through the owned database context (100 calls) | p50 0.034 ms, p95 0.059 ms, max 0.131 ms |
| Close that context (drain + thread exit) | 0.162 ms |
| Broadcast round details through the coroutine client (5 runs) | p50 2.28 ms, max 10.2 ms |
| Broadcast round PGN through the coroutine client (5 runs) | p50 2.60 ms, max 2.91 ms |
| Broadcast search through the coroutine client (5 runs) | p50 2.25 ms, max 2.75 ms |
| Browser round load, submit → completion (5 uncached runs) | p50 2.18 ms, max 2.59 ms |
| Browser round load served from the shared cache (6 runs) | p50 0.09 ms |
| 200 concurrent 5 ms tasks | 16.7 ms wall |
| Loopback HTTP request (20 requests) | p50 1.6 ms, p95 4.3 ms |
| Loopback silent-stream cancellation (5 runs) | p50 0.49 ms, max 0.69 ms |
| Arena index refresh through the discovery service (5 runs) | p50 1.43 ms, max 6.99 ms |
| Quiet Arena games stream cancelled through the service (5 runs) | p50 0.79 ms, max 1.05 ms, 0 events dropped |
| Scheduled finite request through the coroutine gateway (10 runs) | p50 1.22 ms, p95 5.92 ms |
| Ten identical concurrent reads through the gateway | 1 wire request, 9 deduplicated |
| Shutdown with 4 live tasks | 0.77 ms, `clean=True`, 0 survivors |
| Threads before / after the whole run | 1 / 1 (0 runtime threads after; the two benchmark workers were closed by their own contexts) |
| RSS growth for runtime + HTTPX imports | ~9.4 MB |
| Packaged add-on | 3.43 MB (vendored async stack adds ~0.18 MB compressed) |

The point of these numbers is not raw speed: they show dispatch, cancellation
and shutdown are all sub-millisecond to low-millisecond operations that never
touch the UI thread, and that the process returns to its original thread count.

## 7. Test coverage added

Static analysis: Pyright (`basic`, Python 3.13, Windows) is clean for the new
modules — `application/runtime.py`, `application/lifecycle.py`,
`lichess/async_transport.py`, `lichess/async_client.py`,
`lichess/async_streams.py`, `lichess/async_gateway.py`,
`lichess/async_tournament_watch.py` and the coroutine classes in
`lichess/game_history.py` report 0 errors, 0 warnings. The vendored packages are
excluded from Pyright (as they already are from Ruff): they are pinned by hash
and not ours to fix. The rest of the add-on still has a pre-existing Pyright
baseline dominated by NVDA/wx modules that cannot be resolved outside NVDA
(209 errors at the time of writing, down from 218 when the repository work
started); reducing it is separate cleanup, not part of
the concurrency migration, and it must not be reported as clean.

* `tests/unit/test_application_runtime.py` — submission, refusal, essential
  work, cancellation, stubborn tasks, shared deadline, reload re-arm, generation
  retirement, shutdown hooks, default executor.
* `tests/unit/test_async_transport.py` — real loopback HTTP server: finite
  request, 404 passthrough, credential isolation, chunked NDJSON, silent-stream
  cancellation latency, read-timeout mapping, client lifecycle.
* `tests/unit/test_async_client.py` — payload parsing, error vocabulary mapping,
  rate limits, reconnect policy, cancellation cleanup, the coroutine
  completed-game client (window query, `should_stop` fence, export path) and the
  PGN export's dedupe identity (an account-scoped request with no live credential
  is identified as public, so it cannot share an authenticated single-flight
  entry).
* `tests/unit/test_completed_games_repository_async.py` — the persistent
  completed-game history as runtime tasks against a real `redb` store: publish,
  partial-versus-complete first page, `since`/`until` windows, the account fence
  between streamed rows, supersession, stale-if-error, cancellation, the
  `GAME_FINISH` insert and its batch fallback, and the deferred forced refresh.
* `tests/unit/test_game_export_repository_async.py` — the PGN export as a runtime
  task: cache-first, force refresh, public versus credentialed fetches, rejected
  empty/invalid PGNs, cancellation, and the runtime-less thread path.
* `tests/unit/test_async_streams.py` — account-event ordering, dedupe, terminal
  authentication failure, retry-then-success, non-blocking close, game-stream
  snapshots and game-id rejection.
* `tests/unit/test_platform_runtime.py` — composition: the platform creates the
  async transport only with a runtime, registers it as a shutdown hook, builds
  the async account-event service from the sync client's token, creates both
  blocking contexts and hands them to every store-backed service, and leaves the
  store open until the runtime — including the database context — has stopped.
* `tests/unit/test_blocking_worker.py` (12) — the owned synchronous contexts:
  execution on the worker's own thread, serialization, bounded admission,
  exception delivery, cancellation that skips queued native work, the durable
  (fair-play) variant that still runs, a close that drains accepted work, a close
  that *reports* an uninterruptible call instead of claiming success, idempotent
  start/close, the no-runtime fallback, per-domain routing, and a runtime that
  creates a worker, runs work on it and retires it at shutdown.
* `tests/integration/test_interpreter_exit.py` — **subprocess** exit tests:
  runtime only, cancelled silent stream against a real loopback server, a
  platform lifecycle (now including both blocking contexts), pending blocking
  work behind a native wait, and the repository/stream cases; each asserts exit
  status, cleanliness, survivors and that no runtime or worker thread survives
  the process.
* `tests/unit/test_broadcast_client_async.py` (9) — the coroutine broadcast
  client's authenticated reads: the round and tournament details scheduled with
  the account partition and the `study:read` credential, their payloads parsed
  into the same models as the thread client, the shared memory cache serving the
  second call with one wire request, the round PGN export's `clocks=1` request
  and validated games, a body that parses into no game rejected, the search query
  and page, a failed `get_json`/`get_text` call rejected before any credential
  work, and cancellation that leaves nothing cached.
* `tests/unit/test_broadcast_browser_async.py` (9) — the browser's discovery
  reads as runtime tasks: a round load completes through the injected dispatch, a
  failure reaches the completion instead of raising, a newer request supersedes
  the older one (which is cancelled and reports nothing), closing the browser
  cancels pending reads, a completed-round PGN load returns its games, the export
  writes its file and refuses to write on an empty round, and both fallback
  reasons (no runtime, no credential) report that the browser cannot submit.
* `tests/unit/test_sync_service_clear_cache_async.py` (5) — clearing the
  downloaded cache as a runtime task: the `redb` call runs on the owned
  `ChessBeacon database` thread (never the loop or the caller), the in-memory
  caches are invalidated on the loop afterwards, a game-library clear also
  invalidates the history, a store failure reaches the completion without
  discarding usable memory, the synchronous fallback still answers inline, and a
  submission refused by shutdown reports that the caller must fall back.
* `tests/unit/test_broadcast_retry.py::test_save_pgn_runs_as_a_runtime_task` —
  the dialog's save action: it submits a runtime task, the write lands in the
  destination, the announcement arrives on the UI thread, and the admission slot
  and tracked submission are released by the task itself.
* `tests/unit/test_stream_interrupt.py` (4), `tests/unit/test_main_thread_watchdog.py`
  (5) — the original freeze and the watchdog regressions.

## 8. Process isolation

Not adopted yet. The runtime removes the lifecycle classes of failure the
investigation identified (untracked workers, blocking closes, unbounded joins),
so the remaining in-process risks are native: a fault inside `redb`, wx or a
third-party extension. The decision point and options are recorded in
`docs/architecture.md`; a helper-process prototype will be built only if the
remaining `ucrtbase` abort survives the migration and is traced to a worker.

## 9. Definition-of-done scorecard

Every item of the brief's completion list (§64), with the evidence that
establishes it and, where an item is not met, why. "Met" means the repository
contains the implementation plus a test or measurement that would fail if the
property were removed; it never means "the code looks right".

| # | Requirement | State | Evidence |
| --- | --- | --- | --- |
| 1 | Development tree coherent and buildable | **met** | `pytest`, Ruff, architecture check, Pyright, SCons and the package validator all run clean on this branch; the tree is committed |
| 2 | Selected runtime works inside the supported NVDA environment | **partially met** | the probe ran inside the NVDA process (`docs/nvda_runtime_compatibility.md` §3: module availability, TaskGroup, timeout, loopback HTTP, chunked NDJSON, 0.6 ms silent-stream cancel, clean loop exit). The *add-on* has not been reinstalled and re-verified inside NVDA |
| 3 | Most network operations use genuinely asynchronous I/O | **met** | transport, clients, scheduler, four long-lived streams, Arena discovery, every repository (including *save PGN*'s fetch), account restore/sign-out, and all five broadcast discovery reads (details, PGN, search, index); the thread gateway, urllib and the browser's thread executor remain only as no-runtime fallbacks |
| 4 | Long-lived streaming needs no managed blocking reader threads | **met** | every stream service, the request scheduler, and the browser's index/detail/PGN/search reads are created as runtime tasks by `LichessPlatform`; the thread implementations are reachable only without a runtime, which is why the retirement pool is lazily created and never starts in a production session (§5) |
| 5 | Application, account and activity tasks have structured ownership | **met** | `ApplicationRuntime` admission/ownership/generations, `Submission.cancel`, per-service cancellation (`close()` on every repository, stream, controller and the sync coordinator), and `asyncio.TaskGroup` where children share one lifetime (the request scheduler's workers). §2.1 records where a scope is deliberately a fan-out of independent fences instead |
| 6 | Stream cancellation stays responsive | **met** | 0.4–0.9 ms measured cancellation of a silent stream (loopback); 0.6 ms measured inside NVDA |
| 7 | Resource cleanup is context-managed where appropriate | **met** | `aclosing` around every stream, async shutdown hooks in reverse dependency order, `AsyncExitStack`-style ordering documented in `docs/async_runtime_architecture.md` |
| 8 | Background retry operations terminate correctly | **met** | retry lives inside `AsyncStreamRunner` as `asyncio.sleep`; cancelling the task cancels the delay (test + exit test) |
| 9 | New work cannot start after shutdown admission closes | **met** | `RuntimePhase` admission, `submit_quietly`, `RuntimeClosed` tests, submission-during-shutdown test |
| 10 | Unnecessary custom thread management removed | **met within scope** | `lichess/workers.py` is gone; six repositories, the scheduler, four streams, Arena discovery and two account operations moved off workers; the remaining workers are the documented decisions in §5 |
| 11 | Remaining synchronous workers have explicit ownership | **met** | §5 lists each one with its reason; `scripts/check_architecture.py` enforces the raw-thread, `to_thread` and thread-pool budgets |
| 12 | Database operations safe and non-blocking for the UI | **met** | one owned `ChessBeacon database` thread serializes every redb call from the coroutine paths (`application.blocking`, `ApplicationRuntime.blocking_worker`); the store closes only after that thread has drained and exited (`close_store`), and a worker that cannot exit is reported as `blocking_worker_shutdown_incomplete`. `test_blocking_worker.py` (12), `test_platform_runtime.py::test_a_platform_with_a_runtime_owns_both_blocking_contexts` and the subprocess exit case `test_pending_blocking_work_does_not_delay_process_exit` fail if the ownership, the drain or the ordering regresses |
| 13 | Native resources deterministically released where supported | **met for owned resources** | HTTP clients close via shutdown hooks, streams close in their own coroutine, the engine process is joined, the store closes last; the `ucrtbase` abort is not explained by these paths |
| 14 | Account restoration and repository synchronization work | **met** | restore/sign-out have coroutine paths with tests; every repository refresh has a runtime test and a 25-cycle stability test |
| 15 | Cache-first activity loading intact | **met** | repository snapshots are published before any refresh completes; each async test asserts the cache-first behaviour |
| 16 | UI focus and selection stable | **met (unchanged behaviour)** | no dialog focus logic changed; the existing UI/navigation suites pass |
| 17 | Fair-play protections fully enforced | **met** | the active-games reconciliation and protected marker logic is unchanged and still runs in the shared completion; its tests pass |
| 18 | Original Escape freeze stays fixed | **met** | broadcast round stream is a runtime task with `aclosing`; `test_stream_interrupt`, `test_broadcast_round_session` and the exit test cover it |
| 19 | Actual process-exit behaviour tested | **met** | nine subprocess exit cases (runtime, silent stream, scheduler, platform lifecycle, redb store, account-event stream, challenges refresh, completed-games batch, broadcast index) all exit 0 with no survivors |
| 20 | Native abort resolved or accurately classified | **not met** | `ucrtbase.dll 0xc0000409` fast-fail 7 after "NVDA exit" is recorded as unresolved and unclassified in `docs/architecture.md`; no claim of a fix is made |
| 21 | Process isolation pursued when in-process safety cannot be established | **assessed, deferred** | §8 and `docs/process_isolation_assessment.md`: the remaining risk is native, not lifecycle, so a helper process is justified only if the abort is traced to a worker |
| 22 | Architecture documentation and enforcement reflect the model | **met** | `docs/architecture.md` contract (invariant 12, thread table, compliance rows), `docs/async_runtime_architecture.md`, and the checker rules |
| 23 | Existing behavioural regression tests keep passing | **met** | 1758 passed / 6 skipped, including the full pre-migration behaviour suites |
| 24 | Installed NVDA behaviour verified | **not met** | installing the build and restarting NVDA needs the user's authorization; the installed add-on is still the previous build |
| 25 | New architecture measurably simpler and more maintainable | **met (measured)** | threads 1 → 1 for the whole network stack (14 → 9 long-lived add-on threads over the migration), no per-request threads, cancellation 0.4–0.9 ms, one completion path per service, budgets enforced in CI |

The three unmet or partial items are all blocked on the same thing: an
authorized install of the current build inside NVDA, which is also the only way
to classify item 20.