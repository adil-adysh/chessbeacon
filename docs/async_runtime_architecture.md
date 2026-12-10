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

## 2. Task scopes

There is no single global "root task"; the scopes below are enforced by
*ownership* — each task names its owner, generation and exit path.

```text
Application runtime (one loop, one thread)
│
├── account scope          generation-tagged, cancelled on sign-out / account switch
│     account events stream, restore, sign-in/out, old-stream retirement
│
├── public-data scope      no credentials, cancelled only at shutdown
│     broadcast index, arena discovery, public metadata, spectator stream
│
├── activity scope         owned by a dialog or session object
│     broadcast round stream, game stream, activity-specific refresh
│
├── shared infrastructure  lives for the whole runtime
│     HTTP client pool (closed by a shutdown hook)
│
└── remaining OS threads   tracked by application/lifecycle.py
      retirement pool, UI watchdog, sound sink, engine workers, credentials
```

| Scope | Created by | Cancelled by | Generation |
| --- | --- | --- | --- |
| Account | `LichessAccountService` via `AsyncAccountEventService` | `close()` on the stream service; account session retirement | account session generation |
| Public data | repositories / discovery tasks | runtime shutdown | application generation |
| Activity | `WatchGameDialog`, `WatchLiveDialog`, broadcast browser | the dialog/session that created it (`close()`) | activity/game id identity |
| Infrastructure | `LichessPlatform.__init__` | runtime shutdown hooks | n/a |
| Finite requests | `AsyncLichessApiGateway` (one supervisor task on the runtime) | `close()` / `aclose()` shutdown hook | application generation |

Because `asyncio.TaskGroup` waits for children on normal exit, long-lived
services are **not** placed in a group that is expected to exit on its own.
They are tasks whose lifetime is ended by an explicit `cancel()`, and the
`AsyncStreamRunner` closes the stream it opened in its `finally`.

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

## 5. Shutdown ordering

`GlobalPlugin.terminate()` performs, in order:

1. close admission (runtime + worker registry) — new ordinary work is rejected;
2. stop the UI heartbeat timer and the UI watchdog;
3. ask retained windows to `prepare_for_shutdown()` and close them through a
   fresh wx event (NVDA ends its own modal loops);
4. stop dialog engines;
5. `platform.close()` — sync service, repositories, account service, gateway, store;
6. stop the retirement pool (blocking closes finish or are reported);
7. `runtime.shutdown(deadline)`:
   a. cancel every task, await with one monotonic deadline (`asyncio.wait`, so a
      task that swallows cancellation cannot extend it),
   b. run shutdown hooks in reverse registration order (the request scheduler,
      then the HTTP clients, then the `credentials` and `database` blocking
      contexts — registered first, so retired last), with at most half of the
      remaining time reserved for them, so the finalisation below still fits
      inside the caller's deadline,
   c. shut down async generators and the default executor,
   d. stop and close the loop; the thread exits and records it;
8. `platform.close_store()` — the store closes only now, when no database thread
   can still be inside a transaction;
9. `lifecycle.join_all(deadline)` — join remaining OS threads;
10. log "teardown complete" only if both reports are clean; otherwise log the
    degraded summary and the surviving task/worker stacks.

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

`BlockingWorker` guarantees:

* **One thread per domain.** Native state is never entered by two threads, and
  writes commit in submission order.
* **Bounded admission.** A coroutine waits for a slot before its call is queued,
  so a burst of refreshes cannot queue unbounded native work.
* **Honest cancellation.** Cancelling the awaiting coroutine stops a call that
  has not started yet (`skip_if_cancelled`, on by default) and never pretends a
  call already running was interrupted. The fair-play marker write passes
  `skip_if_cancelled=False`: a restarted add-on must not forget that
  competitive games were active.
* **Deterministic close.** `aclose()` refuses new work, queues the exit sentinel
  *behind* everything already accepted, waits for the thread to signal its own
  exit, and returns whether it did. On timeout it logs and records
  `blocking_worker_shutdown_incomplete` rather than reporting success — the
  thread is a daemon, so it cannot block interpreter exit, but nothing claims it
  is gone.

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
