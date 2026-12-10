# Asynchronous runtime architecture

This is the design description of ChessBeacon's structured-concurrency layer:
who owns which task, how cancellation and errors propagate, and how the whole
thing shuts down. The normative rules remain in `docs/architecture.md`
("NVDA responsiveness and process-safety contract"); this document explains the
implementation that satisfies them.

## 1. Two execution contexts, one boundary

```text
NVDA UI thread (wx event loop)                 ChessBeacon runtime thread (asyncio loop)
------------------------------                 ------------------------------------------
keyboard scripts, dialogs, focus               all HTTP, streams, retries, sync
speech, timers, presentation                   one loop, started once per process
reads immutable snapshots                      publishes snapshots via wx.CallAfter
runtime.submit(factory)  --thread-safe-->      asyncio.Task
wx.CallAfter(callback, snapshot)  <--publish---  result
```

* `application/runtime.py` owns the loop, the tasks and admission control.
* Nothing else may create an event loop. `scripts/check_architecture.py`
  (`event-loop-ownership`) fails the build if any other module calls
  `asyncio.run`, `asyncio.Runner`, `new_event_loop`, `get_event_loop`,
  `run_until_complete` or `run_forever`.
* The UI thread never calls `.result()` on a submission and never awaits a task.
  It submits, and receives state through `wx.CallAfter`.

## 2. Explicit readiness & TaskScopes

`ApplicationRuntime.start(wait=False)` starts the background loop thread asynchronously without blocking NVDA's UI thread and transitions across explicit `RuntimePhase` states (`CREATED` -> `STARTING` -> `RUNNING` -> `QUIESCING` -> `TERMINATING` -> `TERMINATED` / `FAILED`). Submissions received during `STARTING` are queued in a bounded deferred buffer and flushed once `RUNNING` is reached (or cleanly retired on failure/shutdown). Pre-start or in-factory cancellations abort atomically before creating or running a task and close abandoned coroutines without warnings.

Tasks are grouped into explicit `TaskScope` lifetimes created via `runtime.create_scope(scope_id, kind=...)` (`TaskScopeKind`: `INFRASTRUCTURE`, `PUBLIC_DATA`, `ACCOUNT`, `ACTIVITY`):

```text
ApplicationRuntime (one loop, one thread)
│
├── INFRASTRUCTURE scope  (lifetime of runtime)
│     AsyncLichessApiGateway worker, transport shutdown hooks
│
├── PUBLIC_DATA scope     (cancelled at shutdown)
│     broadcast index, arena discovery, public metadata, spectator stream
│
├── ACCOUNT scope         (generation-tagged; retired on sign-out / account switch)
│     account events, async restore/init, completed-games sync, challenges, active games
│
├── ACTIVITY scope        (owned by a dialog or session; retiring cancels only that activity)
│     broadcast round stream, game stream, My Games query/PGN review tasks
│
└── BlockingWorker domains (ChessBeacon database [cap=8], ChessBeacon credentials [cap=4])
      physically bounded deque + Condition, persistent exit signal, owner-only close
```

Retiring a scope (`runtime.retire_scope(scope_id)`) cancels and detaches only tasks owned by that scope, leaving unrelated public or account scopes unaffected.

## 3. Cancellation semantics

| Trigger | Mechanism | Guarantee |
| --- | --- | --- |
| User closes an activity | `submission.cancel()` | returns immediately; the coroutine closes its response; the UI thread is never blocked |
| Sign-out / account switch | account stream `close()` + policy reset | the account generation stops publishing; fair-play state is **not** cleared by cancellation |
| Add-on unload | `runtime.close_admission` then `shutdown` | no new work; tasks cancelled and awaited within one deadline |
| NVDA quit/restart | same as unload | HTTP clients closed by shutdown hooks, loop stopped and joined, remaining threads joined with stacks logged |

Cancellation is never inferred from a socket close. A coroutine that owns a
response cancels by unwinding: `await` raises `CancelledError`, `finally` runs,
the response closes. `AsyncStreamRunner` re-raises `CancelledError` rather than
classifying it as a stream failure.

## 4. Error boundaries

| Failure | Handling |
| --- | --- |
| Transient network error in a stream | classified by `classify_stream_failure`; retried with bounded backoff inside the stream task |
| Terminal stream failure (401/403/404/protocol) | reported through `on_terminal`, state becomes FAILED, task ends |
| Rate limit (429) | cooldown recorded by the gateway/client; the stream retries after the cooldown, never hot-loops |
| Malformed payload | `ValueError`, treated as protocol failure; the stream reconnects rather than killing the runtime |
| Unexpected exception inside a task | recorded as `FAILED` with the exception name, logged with traceback; **other tasks keep running** |
| Exception during shutdown | the shutdown report records it; cleanup continues and the report is marked degraded |

A failed task never takes down unrelated services: tasks are independent
`asyncio.Task`s, not siblings inside a shared `TaskGroup`. Product code therefore
does not put long-lived services in one `TaskGroup` (exiting a group waits for
its children). `asyncio.TaskGroup` is the recommended tool only for a *bounded
fan-out inside one task*, where cancelling the siblings is the desired
behaviour; the in-NVDA probe verifies that it works there.

## 5. Shutdown ordering & truthful outcomes

`GlobalPlugin._terminate_unchecked()` establishes **one monotonic application-wide shutdown budget** (`_TOTAL_SHUTDOWN_BUDGET_SECONDS = 3.0`) so every cleanup phase consumes the remaining budget rather than accumulating independent full timeouts:

1. close admission (runtime + worker registry) — new ordinary work is rejected;
2. stop the UI heartbeat timer and the UI watchdog;
3. ask retained windows to `prepare_for_shutdown()` and close them via fresh wx events;
4. stop dialog engines and sound sink (`_run_bounded_teardown` within remaining budget);
5. `platform.close()` — sync service, repositories, account service, gateway (does **not** close `redb` prematurely);
6. stop the stream retirement pool within remaining budget;
7. `runtime.shutdown(remaining)`:
   a. transition phase to `TERMINATING`, fail/retire deferred submissions before factory execution,
   b. cancel active tasks and await completion up to the shared deadline (never abandoning unfinished coroutine `finally` blocks silently),
   c. run shutdown hooks in reverse registration order, recording typed `CleanupHookResult` (`SUCCEEDED`, `FAILED`, `TIMED_OUT`),
   d. shut down async generators and the default executor, capturing explicit booleans,
   e. stop and close the event loop and join the loop thread;
8. `platform.close_store()` runs via the database owner hook / post-runtime check **only** when `db_worker.stats().closed` confirms no database worker remains active;
9. `lifecycle.join_all(remaining)` — join remaining registered OS threads;
10. publish `RuntimeShutdownReport` (`clean` is `True` only when admission closed, zero tasks survived, zero workers survived, all hooks succeeded, asyncgens & executor stopped, loop closed, thread exited, and no deadline expired). Subsequent `runtime.check_recovery()` calls report recovered workers without overwriting the original failure report (`_first_incomplete_report`).

## 6. Resource ownership

| Resource | Owner | Released by |
| --- | --- | --- |
| `httpx.AsyncClient` per credential | `AsyncLichessTransport` | runtime shutdown hook (`aclose`), or `retire_token` on account switch |
| Scheduler task and queued finite requests | `AsyncLichessApiGateway` | `aclose()` shutdown hook (registered after the clients, so it runs first) |
| Database / credential worker thread | `ApplicationRuntime.blocking_worker` | its own `aclose()` shutdown hook (registered first, so it runs last) |
| Stream response | the coroutine iterating it | `contextlib.aclosing` / `async with` inside the coroutine |
| asyncio task | the service that submitted it | `submission.cancel()` or runtime shutdown |
| OS thread | `application.lifecycle` record | the thread itself on exit; joined by `join_all` |
| Retirement worker | `streaming.retirement` pool | `retirement.shutdown()` |
| UI timer | the dialog | `wx.CallLater.Stop()` |
| Engine process | `engine.service` | engine close path, joined at dialog shutdown |

Resource cleanup is context-managed where the resource is a coroutine-scoped
object (HTTP responses, stream generators) and registry-managed where it is a
process-wide thread or client.

## 7. Adding a new background operation

1. Is it network, streaming or CPU-light IO? → submit a task to the runtime.
2. Is it a *finite* Lichess request? → `await gateway.execute(identity, coroutine,
   priority=…)` on the platform's `AsyncLichessApiGateway`; never call the
   thread gateway from the loop, and never perform the request outside the
   scheduler (that would lose single-flight, priority order and the shared 429
   cooldown).
3. Is it a long-lived stream? → reuse `AsyncStreamRunner` with
   `open_stream`/`consume`/`close_stream` coroutines; do not hand-roll retries.
4. Is it synchronous native work (redb, Credential Manager, audio, UCI)? →
   use a dedicated worker registered with `application.lifecycle`, never a
   one-off daemon thread.
5. Does it publish state? → build an immutable snapshot and publish with the
   injected `dispatch` (`wx.CallAfter`); re-check the generation and window
   lifetime inside the callback.
6. Does it need cleanup on unload? → register a runtime shutdown hook (async) or
   a lifecycle worker with `essential=True`; never rely on interpreter exit.

`scripts/check_architecture.py` enforces the mechanical parts: one event loop,
a shrinking raw-thread budget, a per-module `to_thread` budget (so blocking work
cannot hide behind a coroutine), a per-module `ThreadPoolExecutor` budget (the
engine's single UCI worker is the only retained pool), and no UI imports in
network/application layers.

## 7a. Synchronous execution contexts

Two kinds of work cannot become coroutines: `redb` transactions and Win32
Credential Manager calls are synchronous native APIs. They must not run on
NVDA's thread, and they must not run on the loop either. `application/blocking.py`
owns them in *named contexts*:

```text
coroutine on the runtime loop
    await contexts.run_database(_apply_batch, ...)
    -----------------------------> ChessBeacon database thread (one, serialized)
    <----------------------------- result delivered to the loop thread
```

| Context | Thread | Work it owns | Bound |
| --- | --- | --- | --- |
| `database` | `ChessBeacon database` | every redb read/write the coroutine paths perform: the completed-game cursor read, rows+cursor write and game-finish insert, the PGN export's validate-and-persist step, the Arena dataset write, the broadcast index write, the terminal account-state publication | 8 calls in flight |
| `credentials` | `ChessBeacon credentials` | the saved-token read, token clearing, and the protected fair-play marker write | 4 calls in flight |

Both are created through `ApplicationRuntime.blocking_worker`, which registers
the close as a shutdown hook *at creation time*. Hooks run in reverse
registration order, so the request scheduler and the HTTP clients are retired
first and the native contexts are the last thing the runtime stops; the
persistent store is closed after that (`LichessPlatform.close_store`), which is
what makes the store's close ordering an observed property instead of a hope.

`BlockingWorker` guarantees (CB-35, CB-36, CB-37):

* **Complete database ownership.** When initialized with `defer_store_open=True`, `LichessPlatform.initialize_async()` opens `redb`, inspects/migrates schema, restores bounded projections (`page_size=50`), executes indexed keyset queries, commits batch+cursor updates atomically, and executes physical `close_store()` via `on_close` inside the single `ChessBeacon database` worker.
* **Physical queue capacity.** Capacity bounds track total physical queued + running + pending-durable entries via a bounded `deque` and `Condition` (non-blocking async admission check; never blocks the loop or UI thread). Cancelling a non-durable item (`skip_if_cancelled=True`) removes/skips it cleanly and frees capacity once; cancelling a durable waiter (`skip_if_cancelled=False`) retains capacity until physical execution completes.
* **Lost-exit elimination.** `_thread_exited` and `_exit_waiters` are initialized under lock before thread start and sentinel enqueue so fast exits before or concurrent with `aclose()` never drop wakeup notifications, and `aclose()`/`on_close()` failures surface cleanly into `RuntimeShutdownReport`.

Because both contexts exist only when the composition has an application
runtime, `asyncio.to_thread` survives in exactly one place: the fallback inside
`application/blocking.py` for a composition without a runtime. The checker's
`to-thread-budget` now allows that single call and nothing else, so a repository
that regresses to the default executor fails CI.

## 8. Diagnostics

The runtime can be given the application diagnostic sink
(`set_diagnostic_sink`). It records task-level lifecycle events — start, the
shutdown window, cancellation requests, cancellation, failure and the shutdown
outcome — each with the task name and, for failures, the exception *category*
— never payloads, tokens or move data. Task names are static identifiers chosen
by the code that submits the task; no account, game or move data is included:

| Event | When |
| --- | --- |
| `runtime_started` | the loop thread is ready |
| `runtime_shutdown_started` | shutdown began, `reason_code` carries the number of live tasks, so an exit window is visible in the log even when the process dies afterwards |
| `task_cancel_requested` | a submitted task was asked to cancel (`reason_code` = owner and generation) |
| `task_cancelled` | a submitted task finished cancelled (`reason_code` = `requested` or `external`) |
| `task_failed` | a task finished with an exception (operation = task name, reason_code = exception class) |
| `runtime_shutdown` | shutdown finished, outcome `completed` or `incomplete`; an incomplete outcome names the surviving task names (bounded) so a crash investigation can tell which service was still alive |
| `blocking_worker_started` | a synchronous execution context started (`reason_code` = capacity) |
| `blocking_worker_terminated` | the context drained and its thread exited before the loop stopped |
| `blocking_worker_shutdown_incomplete` | the context could not exit inside the shutdown window; the outcome is reported, never assumed |

A missing or failing sink cannot change behaviour: the runtime wraps the call in
`record_diagnostic`, which contains sink failures and logs one warning.

## 9. What is deliberately not here

* No `ThreadPoolExecutor` for network work: cancelling a future does not stop a
  running function, and a blocked socket keeps its thread alive. The engine's
  single UCI worker (`engine/service.py`) is the only retained pool — it owns a
  subprocess with blocking pipes — and the thread-pool budget enforces that.
* No `asyncio.to_thread` around blocking stream reads.
* `asyncio.to_thread` is no longer used for native store or credential work:
  `application/blocking.py` owns one thread per domain (see §7a), and the only
  remaining `to_thread` call in the product code is that module's fallback for a
  composition without an application runtime. `scripts/check_architecture.py`
  enforces it with a `to-thread-budget` that allows exactly that one call, so a
  migrated module that regresses to the default executor fails CI.
* A worker that cannot stop in time is *reported*, not hidden:
  `blocking_worker_shutdown_incomplete` names the context and the remaining
  in-flight count, and the thread is a daemon so it cannot hold interpreter exit.

* No second concurrency framework: AnyIO is present only as HTTPX's internal
  dependency; Trio is not used.
* No per-request or per-activity event loop.
* No shared `TaskGroup` for unrelated services.
