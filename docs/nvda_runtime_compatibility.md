# NVDA runtime compatibility for asynchronous infrastructure

This document records what ChessBeacon's asynchronous architecture may rely on
inside the *actual* NVDA runtime, with the evidence for each claim. It is the
compatibility report required before any asynchronous migration.

Observed facts are separated from inferences. Everything in "Verified inside
NVDA" was produced by executing code in the running NVDA 2026.3.1 process on
this machine (10 December 2026); nothing there is extrapolated from system
Python.

## 1. Runtime identity

| Fact | Value | Source |
| --- | --- | --- |
| NVDA version | 2026.3.1 (file 2026.3.1.58288) | `nvda.exe` version resource |
| Embedded CPython | 3.13.17 | `python313.dll` file version |
| Architecture | win_amd64 (x86_64) | PE machine `0x8664` of bundled `_asyncio.pyd` |
| Bundled stdlib | `library.zip` (2449 entries) | `C:\Program Files\NVDA\library.zip` |
| Installed add-on under test | `accessibleLichess` (ChessBeacon), running | NVDA add-on list |

## 2. What the embedded distribution provides

### Standard library, present

`library.zip` contains the complete `asyncio` package:

```
asyncio/{__init__,base_events,base_futures,base_subprocess,base_tasks,constants,
        coroutines,events,exceptions,format_helpers,futures,locks,log,mixins,
        proactor_events,protocols,queues,runners,selector_events,sslproto,
        staggered,streams,subprocess,taskgroups,tasks,threads,timeouts,
        transports,trsock,unix_events,windows_events,windows_utils}.pyc
```

Notably `taskgroups.pyc` (`asyncio.TaskGroup`), `timeouts.pyc`
(`asyncio.timeout`), `queues.pyc` (`asyncio.Queue`, `PriorityQueue`),
`runners.pyc` (`asyncio.Runner`), `windows_events.pyc` and
`proactor_events.pyc` (the Windows `ProactorEventLoop`) are all present.

Also present, and relevant to the architecture: `selectors`, `socket`, `ssl`,
`contextvars`, `concurrent/futures`, `queue`, `http/client`, `urllib/*`,
`contextlib`, `dataclasses`, `json`, `logging`, `threading`, `typing`.

`queue.Queue` in Python 3.13 has `shutdown()` / `queue.ShutDown`; verified in
process (`hasattr(queue.Queue, "shutdown") == True`).

### Standard library, absent

Still absent from NVDA 2026.x (as previously documented): `sqlite3` and
`zoneinfo` among others. ChessBeacon must not reintroduce either.

### Native extension modules, present

`_asyncio.pyd`, `_overlapped.pyd`, `_socket.pyd`, `select.pyd`, `_ssl.pyd`,
`_queue.pyd`, `_contextvars` (builtin), `_cffi_backend.pyd`, plus
`libssl-3.dll` / `libcrypto-3.dll`. The presence of `_asyncio.pyd` and
`_overlapped.pyd` means the C-accelerated event loop and overlapped Windows I/O
are available, so the default `ProactorEventLoop` is usable, including
`asyncio.start_server`, `open_connection` and `create_subprocess_exec`.

### Third-party packages shipped by NVDA

`certifi` 2026.10.23, `idna` 3.20, `urllib3` 2.8.0, `typing_extensions`.
HTTPX, httpcore, h11, anyio, sniffio and trio are **not** provided.

## 3. Verified inside the running NVDA process

Method: the NVDA Python console (Tools → Python console), driven through the
NVDA MCP bridge, executing `importlib.util.find_spec` for each module and then
`scripts/nvda_asyncio_probe.py` on a background thread. Results were written to
`%TEMP%\cb_asyncio_probe.json`; the console traceback (if any) and NVDA's log
were checked afterwards.

### Module availability

| Module | Available in NVDA |
| --- | --- |
| `asyncio` | yes |
| `_asyncio` | yes |
| `_overlapped` | yes |
| `ssl`, `selectors`, `contextvars`, `concurrent.futures` | yes |
| `certifi`, `idna` | yes (NVDA's own copies) |
| `httpx`, `httpcore`, `h11`, `anyio`, `sniffio` | **no** |
| `queue.Queue.shutdown` | yes |

### `queue.Queue.shutdown()` can be used, but is not the shutdown mechanism

Python 3.13's `queue.Queue.shutdown()` / `queue.ShutDown` exists in the NVDA
process (`hasattr(queue.Queue, "shutdown") == True`). It is a good fit for a
dedicated synchronous worker that consumes a bounded queue, and would be the
preferred stop mechanism for the database worker if that is introduced.

It is *not* used for the stream-retirement pool, for two reasons:

* the pool must keep running through teardown (a stream can be retired after the
  application started shutting down), so "stop accepting work" is not the same
  as "stop the pool" — that decision is made explicitly by
  `retirement.shutdown()`;
* `shutdown(immediate=False)` drains the queue but does not interrupt an
  operation already executing, which is exactly the limitation that matters for
  a blocking `close()`. The pool therefore uses explicit sentinels and reports
  workers that are still busy instead of pretending they stopped.

### Behavioural probe (`scripts/nvda_asyncio_probe.py`)

One owned background loop thread (`asyncio.new_event_loop()` +
`run_forever`), work submitted with `run_coroutine_threadsafe`, then a bounded
shutdown: cancel remaining tasks, `loop.stop()`, join the thread, `loop.close()`.

| Probe | Result in NVDA | Result in system Python 3.13.17 |
| --- | --- | --- |
| Loop implementation | `ProactorEventLoop` | `ProactorEventLoop` |
| `asyncio.TaskGroup` completes 3 tasks | ok | ok |
| Exception propagates as `ExceptionGroup`; sibling task cancelled | ok (`ProbeError` caught with `except*`) | ok |
| `asyncio.timeout(0.05)` around a 5 s sleep | times out in 62 ms | 61 ms |
| Raw asyncio HTTP/1.1 request to loopback server | 200 OK, 32 bytes, 1.1 ms | 1.4 ms |
| Cancel a task parked in `StreamReader.readline()` on a silent stream | 0.0 ms | 0.0 ms |
| HTTPX `AsyncClient.get` (vendor path) | 200, body parsed | 200 |
| HTTPX chunked NDJSON stream iteration | 2 lines | 2 lines |
| Cancel a task iterating a *silent* HTTPX stream | **0.6 ms** | 0.5 ms |
| `client.aclose()` | 0.0 ms | 0.0 ms |
| Loop thread exits after `loop.stop()` | yes, 0 pending tasks | yes |
| NVDA crash after the probe | none (event log clean from 11:13 to 11:35) | n/a |

The last two rows matter most: the legacy design blocks a reader thread in
`recv` for the full read timeout (300 s for the broadcast PGN stream), and
cancelling it is impossible on Windows. A cancelled coroutine returned in
**under a millisecond**.

Two surviving-thread snapshots taken during the probe also confirm the current
debt: the running installed build has `ChessBeacon-LichessEvents`,
`ChessBeaconApiGateway-0`, `ChessBeaconEngine_0`, `ChessBeaconSounds` and
`ChessBeaconUiWatchdog` alive, i.e. five long-lived threads created by the
add-on, none of which the add-on can currently enumerate.

### Reproducing the probe

```powershell
# Baseline outside NVDA (same Python version as NVDA's embedded runtime)
python scripts\nvda_asyncio_probe.py
```

Inside NVDA, open the Python console (Tools → Python console) and run one line:

```python
import threading; p = r"D:\nvda-addons\lichess\scripts\nvda_asyncio_probe.py"; src = open(p, encoding="utf-8").read(); ns = {"__name__": "probe", "__file__": p}; exec(compile(src, "nvda_asyncio_probe", "exec"), ns); threading.Thread(target=ns["run_probe"], name="ChessBeaconProbe", daemon=True).start()
```

The probe imports HTTPX from the add-on's `vendor` directory, so it always
exercises the same code the product ships. It writes
`%TEMP%\cb_asyncio_probe.json` and prints nothing to the console.

### Production-stack probe (`scripts/nvda_runtime_probe.py`)

The stdlib probe above proves asyncio *can* run in NVDA. This one asks whether
the classes the add-on now ships do: `ApplicationRuntime` (one owned loop),
`ApplicationRuntime.blocking_worker` (the owned `ChessBeacon database` thread),
`asyncio.TaskGroup`, and `AsyncLichessTransport` over a loopback HTTP server the
probe starts inside the process. It reports loop class, runtime start time, the
blocking call's thread and latency, an HTTP status, an NDJSON stream, silent-stream
cancellation latency, the shutdown report and any surviving thread.

```powershell
python scripts\nvda_runtime_probe.py     # writes %TEMP%\cb_runtime_probe.json
```

Inside NVDA, one line in the Python console (Tools → Python console):

```python
import threading; p = r"D:\nvda-addons\lichess\scripts\nvda_runtime_probe.py"; src = open(p, encoding="utf-8").read(); ns = {"__name__": "probe", "__file__": p}; exec(compile(src, "nvda_runtime_probe", "exec"), ns); threading.Thread(target=ns["run_probe"], name="ChessBeaconRuntimeProbe", daemon=True).start()
```

By default it exercises whatever `globalPlugins.accessibleLichess` is already
loaded, because that is the honest question and it never disturbs the running
plugin; set `CHESSBEACON_PROBE_PREFER_REPO=1` in a developer session to force the
working tree instead. The report records the file path of each imported module,
so the two cases cannot be confused.

Baseline from system Python 3.13.17 (same version as NVDA's embedded runtime):
`ok: true`, `ProactorEventLoop`, runtime start 1.56 ms, blocking call 0.09 ms on
the `ChessBeacon probe database` thread, HTTP 200 with 32 bytes, two NDJSON
lines, silent-stream cancellation 0.49 ms, shutdown 0.75 ms with
`loop_thread_exited: true`, 0 survivors, the blocking worker closed, and no
`ChessBeacon` thread left afterwards. **The in-NVDA run of this probe is still
outstanding**: the MCP bridge in this session does not expose code execution, and
the add-on was not reinstalled, so this document makes no claim about it yet.

## 4. Native dependency packaging

| Package | Version | Ship in add-on | Why |
| --- | --- | --- | --- |
| `httpx` | 0.29.0 | yes | asynchronous HTTP client, streaming, context-managed responses |
| `httpcore` | 1.0.9 | yes | HTTPX's transport (h11 + anyio) |
| `h11` | 0.16.0 | yes | HTTP/1.1 state machine |
| `anyio` | 4.16.0 | yes | HTTPX's structured concurrency layer |
| `sniffio` | 1.3.1 | yes | async library detection |
| `certifi` | (NVDA's) | no | already inside `library.zip`; shadowing it would change TLS trust for every add-on |
| `idna` | (NVDA's) | no | already inside `library.zip` |
| `typing_extensions` | (NVDA's) | no | already inside `library.zip` |

All five vendored packages are pure Python: no wheel contains a native
extension, so there is nothing to compile, and no architecture-specific file is
added. Vendored size is 1160 KiB across 121 files
(`scripts/vendor_async_dependencies.py` prints the exact figure).

Integrity: `scripts/vendor_async_dependencies.py` pins each wheel by URL and
SHA-256, records every extracted file in
`vendor/async_stack_manifest.json`, and its default mode re-verifies the tree
(used by CI). `--sync` is the only supported way to change the vendored tree.

## 5. Decision

Adopt, inside one ChessBeacon-owned background event loop:

* `asyncio` with `asyncio.TaskGroup`, `asyncio.timeout`, `asyncio.Queue` and
  `contextlib.AsyncExitStack`;
* HTTPX `AsyncClient` for Lichess HTTP, including NDJSON/PGN streaming;
* no Trio, and no direct AnyIO use in ChessBeacon code (AnyIO is present only as
  HTTPX's internal dependency);
* no `asyncio.to_thread()` around blocking socket reads, and no
  `ThreadPoolExecutor` for network work.

Anything that still requires a dedicated OS thread must be justified in
`docs/async_migration_report.md` and tracked by the lifecycle registry.

## 6. Open risks (not resolved by this document)

* The build now installed in NVDA is a mid-migration one: its `workspace_dialog.py`
  still hands a float to a `wx.SpinCtrl` and therefore cannot open an activity
  (`TypeError: SpinCtrl.SetValue(): arguments did not match any overloaded call`,
  logged at 15:41:31). The working tree fixes that. Until the fixed build is
  installed, every installed-runtime observation describes the old payload.
* One probe run per configuration is not proof that NVDA's *exit* path is safe.
  `ucrtbase.dll 0xc0000409` (fast-fail 7) has not been reproduced by the probe,
  and it has not been shown to be caused by the previous design either.
  Interpreter-exit tests (subprocess) and controlled NVDA exit experiments are
  still required.
* `asyncio`'s default executor is still a thread pool. Coroutines must not rely
  on it for indefinite blocking calls; dependency code that uses it internally
  must be identified before shutdown.
* NVDA's `library.zip` contents are an implementation detail of a given NVDA
  release. `scripts/check_nvda_runtime_compatibility.py` therefore asserts the
  modules the architecture depends on rather than assuming them.
