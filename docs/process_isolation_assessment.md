# Process-isolation assessment

ChessBeacon runs inside NVDA's process. This document records whether the
asynchronous migration makes that acceptable, which risks remain, and under what
evidence the project would move background services into a helper process.

Status: **Option A (consolidated in-process runtime with complete DB owner isolation & truthful shutdown reporting) retained as the current mainline architecture**, with explicit helper-process contingency (Option C: networking + redb helper with Win32 Job Object) documented below. **Phase 3 resolves all verified lifecycle/concurrency defects (CB-34..CB-53), while historical native exit aborts (`ucrtbase.dll` `0xc0000409`) remain an open host-validation item until long-run installed NVDA soak testing completes.**

## 1. What the migration removes, and what it cannot

| Failure class | Addressed by the runtime? | Why |
| --- | --- | --- |
| UI thread blocked in a socket read | yes | network work is coroutines on the owned loop; the UI thread only submits |
| Closing a response while another thread reads it | yes | the coroutine that holds the response closes it; there is no second closer |
| Shutdown that waits per-stream | yes | one monotonic deadline; per-task cancellation instead of `join(2.0)` per stream |
| Untracked workers surviving add-on unload | yes (lifecycle registry + runtime task table) | every remaining thread and task is enumerable and joined |
| New work starting during teardown | yes | admission closes first; ordinary submissions raise `RuntimeClosed` |
| **Native fault inside a C extension** | **no** | a native crash terminates the process it runs in |
| **Uninterruptible syscall inside a native library** | **no** | cancellation cannot preempt C code |
| **CPython finalization defect** | **partially** | fewer threads and deterministic joins reduce exposure, but do not prove absence |

The last three rows are why process isolation is still on the table.

## 2. Evidence collected so far

Observed, not inferred:

* NVDA 2026.3.1 with embedded CPython 3.13.17; `asyncio`, `_asyncio.pyd`,
  `_overlapped.pyd`, `_ssl.pyd`, `libssl-3` all present
  (`docs/nvda_runtime_compatibility.md`).
* A controlled probe executed **inside the running NVDA process**: loop + task
  group + timeout scope + loopback HTTP + chunked NDJSON + cancellation of a
  silent HTTPX stream in 0.6 ms; loop thread exited with no pending tasks; no
  crash appeared in the Windows Application log for that period.
* The installed (pre-migration) build had five long-lived ChessBeacon threads:
  account events, gateway, engine, sound, watchdog. This is the debt the runtime
  and lifecycle registry now account for.
* Six new Phase 3 subprocess isolation experiments (`baseline_import_only`, `runtime_only`, `httpx_transport_and_gateway`, `platform_memory_backend`, `platform_redb_backend_deferred`, and `repeated_5x_reload`) plus 12 interpreter-exit tests (including failed hooks, async `finally` cleanup, and reload transitions) all exit 0 cleanly (`CLEAN=True`) with zero surviving tasks/workers.
* Historical native faults observed in the Windows Application Event Log on `nvda.exe` (`2026.3.1.58288`, `ucrtbase.dll` `10.0.26100.10248` `0xc0000409` at offset `0xa527e` through `2026-12-10 16:35:26`, plus install-transition `wxmsw32u_core_vc140_x64.dll` `0xc000041d`): these occurred on the pre-Phase-3 installed payload and **have not yet been re-tested interactively inside the live installed NVDA process** after Phase 3 (live NVDA was running during validation without authorization to overwrite/restart the user's primary screen reader).

What the evidence does *not* show: that the abort is gone. A clean probe run and
six clean subprocess exits are necessary but not sufficient.

## 3. Residual native surface

| Component | Native? | Runs where | Containment if it faults |
| --- | --- | --- | --- |
| `redb` (persistent cache) | yes (`redb.pyd`) | exclusively `ChessBeacon database` (`BlockingWorker`), deferred open + owned close | none in-process; premature handle destruction prevented by CB-35 guard |
| wx / MSW / accessibility | yes | UI thread only | none; NVDA owns the UI thread |
| OpenSSL via `ssl` | yes | runtime loop (TLS handshakes) | none in-process |
| `nvwave` / `winsound` audio | yes | sound worker | none |
| UCI engine | separate process | engine worker | already isolated by the OS |
| HTTPX, httpcore, h11, anyio, sniffio | no (pure Python) | runtime loop | n/a |

The only *new* native dependency in this work is none: the async stack is pure
Python. The pre-existing native surface is unchanged.

## 4. Options

### Option A — in-process runtime (current)

One owned asyncio loop, structured tasks, admission control, bounded shutdown,
tracked remaining threads.

* Cost: already paid.
* Residual risk: a fault in `redb`, wx or OpenSSL still takes NVDA down.
* Evidence needed to keep it: repeated installed sessions with no new native
  crash entry, plus a clean NVDA quit/restart cycle.

### Option B — networking helper process

Move Lichess HTTP, streaming, account monitoring, discovery and synchronization
into a helper that NVDA talks to over a local channel.

* Removes from NVDA: OpenSSL/TLS, HTTP parsing, long-lived sockets, the async
  loop itself.
* Leaves in NVDA: wx, `redb`, audio, engine supervision.
* Cost: IPC protocol with request/subscription identifiers and generation
  fencing; process supervision (spawn, crash detection, bounded restart, no
  orphans); packaging a second executable; installer/upgrade handling; a second
  place that must hold credentials or receive tokens.

### Option C — networking + database helper

Option B plus `redb`.

* Additionally removes the remaining native database dependency from NVDA.
* Cost: the persistent cache becomes remote; every repository read either
  becomes asynchronous or is served from an in-memory projection in NVDA. That
  is a larger change than the transport migration.

### Option D — full application-service helper

NVDA becomes a presentation adapter; the helper owns the domain.

* Strongest containment, but the online session, policy and cache state all
  cross a process boundary. Fair-play enforcement would have to be duplicated
  and kept authoritative across IPC, which is a safety regression risk if done
  carelessly.

### Process isolation is not free of risk itself

A helper process can hang, crash, restart-storm, leak orphans or expose a local
endpoint. It must therefore ship with health monitoring, bounded restart and an
ACL-protected channel, and fair-play decisions must stay inside NVDA (or be
verified again on arrival) so that losing the helper can never enable engine
assistance.

## 5. Decision and triggers

Keep Option A while **all** of the following hold:

1. Installed sessions complete broadcast browsing, My Games, account restore and
   engine analysis with no UI stall report and no new `nvda.exe` crash entry.
2. NVDA quit and restart are clean with the add-on loaded (the historical
   fast-fail does not recur).
3. The remaining raw-thread budget in `scripts/check_architecture.py` keeps
   shrinking; no new blocking reader threads are introduced.

Move to **Option B** if any of these occurs, with evidence:

* a native fault is traced to a network-library path (OpenSSL, HTTPX internals,
  or an interpreter-finalization interaction with loop threads);
* a clean NVDA quit still aborts in a way that correlates with network threads,
  and in-process instrumentation cannot separate causes;
* the loop thread cannot be joined reliably inside NVDA across several release
  cycles.

Move to **Option C** only if a fault is traced to `redb` and cannot be contained
in-process; otherwise keep the database in-process, where its transactions are
cheap.

## 6. If a helper process is built: constraints

* IPC over a local channel with an explicit message schema: typed commands,
  request identifiers, subscription identifiers, generation fields, bounded
  queues.
* No blocking IPC wait on the UI thread; all waits are coroutine or
  `wx.CallAfter` based.
* No OAuth token on the command line or in messages if it can be avoided;
  credentials stay in Windows Credential Manager, and the helper receives the
  token over the authenticated channel only for the session that needs it.
* ACL-restrict the local endpoint to the current user; do not listen on
  all interfaces.
* Job Object ownership so the helper dies with NVDA; bounded termination on
  shutdown; orphan detection on startup.
* Fair-play state remains authoritative in NVDA; a missing helper must disable
  engine assistance, never enable it.

## 7. Packaging impact

* Option A: no new native dependency; vendored async stack is 1160 KiB of pure
  Python and adds about 180 KiB to the compressed add-on (3.47 MB total).
* Option B adds a helper executable (and its Python runtime or a frozen build)
  plus IPC code on both sides; the add-on can no longer be a single-folder
  install without shipping the helper alongside it.
* Option C adds the same plus a database protocol; Option D adds the whole
  application as a service.

## 8. Recommendation

Continue with Option A, and treat process isolation as a contingency with a
documented trigger, not as a parallel rewrite. The next evidence that matters is
installed-runtime behaviour: repeated open/close cycles, the original Escape
sequence, a silent-stream cancellation, add-on reload, and NVDA quit/restart with
the migrated build. Until that is recorded, the native abort is unresolved and
must be described that way in every report.
