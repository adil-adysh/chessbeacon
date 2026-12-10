"""Interpreter-exit tests in real subprocesses.

A test that passes inside an interpreter that is still running proves nothing
about process termination: daemon threads and pending tasks only matter when
CPython finalizes. Each case here starts a fresh child process, performs
representative work, shuts the runtime down, exits normally, and the parent
asserts the exit status, the reported shutdown outcome and that no thread
survived.

The silent-stream case uses a real loopback HTTP server owned by the parent, so
the child opens a genuine socket, parks on it, cancels the task and then exits.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ADDON_DIR = REPO_ROOT / "addon"
ADDON_ROOT = ADDON_DIR / "globalPlugins" / "accessibleLichess"
VENDOR_ROOT = ADDON_ROOT / "vendor"

RESULT_MARKER = "RESULT:"


class _SilentHandler(BaseHTTPRequestHandler):
	protocol_version = "HTTP/1.1"

	def log_message(self, *_args) -> None:
		return

	def do_GET(self) -> None:
		self.send_response(200)
		self.send_header("Content-Type", "application/x-ndjson")
		self.send_header("Content-Length", "1048576")
		self.end_headers()
		# Headers only: the stream stays silent until the peer disconnects.
		try:
			while True:
				time.sleep(0.02)
		except (ConnectionResetError, OSError):
			return


def _child_env() -> dict[str, str]:
	env = dict(os.environ)
	env["PYTHONPATH"] = os.pathsep.join([str(ADDON_DIR), str(ADDON_ROOT), str(VENDOR_ROOT)])
	env["PYTHONIOENCODING"] = "utf-8"
	return env


def _run_child(code: str, *args: str, timeout: float = 90.0) -> subprocess.CompletedProcess[str]:
	return subprocess.run(
		[sys.executable, "-c", code, *args],
		capture_output=True,
		check=False,
		text=True,
		timeout=timeout,
		env=_child_env(),
		cwd=str(REPO_ROOT),
	)


def _parse_result(completed: subprocess.CompletedProcess[str]) -> dict:
	assert completed.returncode == 0, (
		f"child exited with {completed.returncode}\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
	)
	assert "Task was destroyed" not in completed.stderr, completed.stderr
	for line in completed.stdout.splitlines():
		if line.startswith(RESULT_MARKER):
			return json.loads(line[len(RESULT_MARKER) :])
	raise AssertionError(f"child produced no result: {completed.stdout}\n{completed.stderr}")


RUNTIME_ONLY = """
import asyncio, json, threading
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime

runtime = ApplicationRuntime(name="ExitProbeRuntime")
runtime.start()
done = threading.Event()

async def work(index):
    return index

async def main():
    for index in range(3):
        runtime.submit(lambda i=index: work(i), name=f"task-{index}", owner="exit-probe")
    await asyncio.sleep(0.05)
    done.set()

runtime.submit(main, name="main", owner="exit-probe")
done.wait(30)
import time
deadline = time.time() + 30
while time.time() < deadline and runtime.active_count() != 0:
    time.sleep(0.01)
finished = len(runtime.finished_snapshot())
report = runtime.shutdown(2.0)
print("RESULT:" + json.dumps({
    "finished": finished,
    "clean": report.clean,
    "loop_exited": report.loop_thread_exited,
    "survivors": len(report.survivors),
    "completed": report.completed,
    "threads": [t.name for t in threading.enumerate()],
}))
"""

SILENT_STREAM = """
import asyncio, json, threading, sys
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_transport import AsyncLichessTransport

base_url = sys.argv[1]
runtime = ApplicationRuntime(name="ExitProbeRuntime")
runtime.start()
transport = AsyncLichessTransport(base_url=base_url, read_timeout=300.0)
runtime.add_shutdown_hook("transport", transport.aclose)
done = threading.Event()
state = {}

async def scenario():
    async def consume():
        async for _line in transport.stream_lines("GET", "/silent"):
            pass
    task = asyncio.create_task(consume(), name="silent-stream")
    await asyncio.sleep(0.4)
    started = asyncio.get_running_loop().time()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        state["cancelled"] = True
        state["cancel_seconds"] = round(asyncio.get_running_loop().time() - started, 4)
    done.set()

runtime.submit(scenario, name="scenario", owner="exit-probe")
done.wait(30)
report = runtime.shutdown(2.0)
print("RESULT:" + json.dumps({
    "cancelled": state.get("cancelled", False),
    "cancel_seconds": state.get("cancel_seconds"),
    "clean": report.clean,
    "loop_exited": report.loop_thread_exited,
    "survivors": len(report.survivors),
    "threads": [t.name for t in threading.enumerate()],
}))
"""

PLATFORM_LIFECYCLE = """
import asyncio, json, threading
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.sync_service import LichessPlatform

runtime = ApplicationRuntime(name="ExitProbeRuntime")
runtime.start()
platform = LichessPlatform(db_path=None, runtime=runtime)
platform.sync_service.warm_up_startup()
platform.close()
report = runtime.shutdown(2.0)
print("RESULT:" + json.dumps({
    "clean": report.clean,
    "loop_exited": report.loop_thread_exited,
    "survivors": len(report.survivors),
    "threads": [t.name for t in threading.enumerate()],
}))
"""


def test_runtime_only_process_exits_cleanly():
	result = _parse_result(_run_child(RUNTIME_ONLY))
	assert result["clean"] is True, result
	assert result["loop_exited"] is True
	assert result["survivors"] == 0
	assert result["finished"] == 4, result  # three tasks plus the coordinating task
	assert all(not name.startswith("ExitProbeRuntime") for name in result["threads"]), result["threads"]


def test_cancelled_silent_stream_does_not_delay_process_exit():
	httpd = ThreadingHTTPServer(("127.0.0.1", 0), _SilentHandler)
	httpd.daemon_threads = True
	server_thread = threading.Thread(target=httpd.serve_forever, name="ExitTestServer", daemon=True)
	server_thread.start()
	host, port = httpd.server_address[:2]
	began = time.monotonic()
	try:
		completed = _run_child(SILENT_STREAM, f"http://{host}:{port}")
	finally:
		httpd.shutdown()
		httpd.server_close()
		server_thread.join(timeout=5.0)
	elapsed = time.monotonic() - began

	result = _parse_result(completed)
	assert result["cancelled"] is True, result
	assert result["cancel_seconds"] is not None and result["cancel_seconds"] < 1.0, result
	assert result["clean"] is True, result
	assert result["loop_exited"] is True
	assert result["survivors"] == 0
	assert all("ExitProbeRuntime" not in name for name in result["threads"]), result["threads"]
	assert elapsed < 60.0, f"child took {elapsed:.1f}s to exit"


PENDING_SCHEDULED_REQUEST = """
import asyncio, json, threading, sys
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_client import AsyncLichessClient
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_gateway import AsyncLichessApiGateway
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_transport import AsyncLichessTransport
from globalPlugins.accessibleLichess.accessible_lichess.lichess.gateway import RequestIdentity

base_url = sys.argv[1]
runtime = ApplicationRuntime(name="ExitProbeRuntime")
runtime.start()
transport = AsyncLichessTransport(base_url=base_url, read_timeout=300.0)
runtime.add_shutdown_hook("transport", transport.aclose)
gateway = AsyncLichessApiGateway(runtime)
gateway.start()
runtime.add_shutdown_hook("gateway", gateway.aclose)
client = AsyncLichessClient(transport)
identity = RequestIdentity(method="GET", endpoint="/silent", accept="application/json")
started = threading.Event()

async def read():
    started.set()
    return await client.get_text("/silent", accept="application/json")

async def scenario():
    runtime.submit(read, name="scheduled-request", owner="exit-probe")

runtime.submit(scenario, name="scenario", owner="exit-probe")
started.wait(30)
# Let the request reach the socket and park on the quiet response body.
import time
time.sleep(0.4)
report = runtime.shutdown(2.0)
print("RESULT:" + json.dumps({
    "scheduled": started.is_set(),
    "clean": report.clean,
    "loop_exited": report.loop_thread_exited,
    "survivors": len(report.survivors),
    "cancel_requested": report.cancelled,
    "threads": [t.name for t in threading.enumerate()],
}))
"""


def test_a_pending_scheduled_request_does_not_delay_process_exit():
	httpd = ThreadingHTTPServer(("127.0.0.1", 0), _SilentHandler)
	httpd.daemon_threads = True
	server_thread = threading.Thread(target=httpd.serve_forever, name="ExitTestServer", daemon=True)
	server_thread.start()
	host, port = httpd.server_address[:2]
	began = time.monotonic()
	try:
		completed = _run_child(PENDING_SCHEDULED_REQUEST, f"http://{host}:{port}")
	finally:
		httpd.shutdown()
		httpd.server_close()
		server_thread.join(timeout=5.0)
	elapsed = time.monotonic() - began

	result = _parse_result(completed)
	assert result["scheduled"] is True, result
	assert result["clean"] is True, result
	assert result["loop_exited"] is True
	assert result["survivors"] == 0
	assert all("ExitProbeRuntime" not in name for name in result["threads"]), result["threads"]
	assert elapsed < 60.0, f"child took {elapsed:.1f}s to exit"


REDB_STORE = """
import json, sys, threading
from pathlib import Path
from globalPlugins.accessibleLichess.accessible_lichess.lichess.persistent_store import PersistentLichessStore

store = PersistentLichessStore(Path(sys.argv[1]))
store.put_dataset(
    namespace="public",
    dataset_key="exit-probe",
    dataset_kind="probe",
    payload={"value": 1},
    revision=1,
    ttl_seconds=60.0,
)
record = store.get_dataset(namespace="public", dataset_key="exit-probe")
backend = store.backend_kind
persistent = store.is_persistent
degraded = store.degraded_reason
store.close()
print("RESULT:" + json.dumps({
    "backend": backend,
    "persistent": persistent,
    "degraded": degraded,
    "stored": record is not None and record.payload == {"value": 1},
    "threads": [t.name for t in threading.enumerate()],
}))
"""

ACCOUNT_EVENT_STREAM = """
import asyncio, json, sys, threading, time
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_client import AsyncAuthenticatedLichessClient
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_streams import AsyncAccountEventService
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_transport import AsyncLichessTransport
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streams import AccountConnectionState

base_url = sys.argv[1]
runtime = ApplicationRuntime(name="ExitProbeRuntime")
runtime.start()
transport = AsyncLichessTransport(base_url=base_url, read_timeout=300.0)
runtime.add_shutdown_hook("transport", transport.aclose)
state = {}

def on_state_change(value):
    state["connected"] = state.get("connected", False) or value is AccountConnectionState.CONNECTED

service = AsyncAccountEventService(
    AsyncAuthenticatedLichessClient(transport, "test-token"),
    runtime,
    on_state_change=on_state_change,
)
service.start()
deadline = time.time() + 20
while time.time() < deadline and not state.get("connected"):
    time.sleep(0.01)
service.close()
report = runtime.shutdown(2.0)
print("RESULT:" + json.dumps({
    "connected": state.get("connected", False),
    "state": service.state.value,
    "clean": report.clean,
    "loop_exited": report.loop_thread_exited,
    "survivors": len(report.survivors),
    "threads": [t.name for t in threading.enumerate()],
}))
"""


ACTIVE_REPOSITORY_SYNC = """
import asyncio, json, threading, time
from types import SimpleNamespace
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
    AccountAuthStatus,
    AccountStateSnapshot,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.repositories import ChallengesRepository

runtime = ApplicationRuntime(name="ExitProbeRuntime")
runtime.start()

class Account:
    def __init__(self):
        self._snapshot = AccountStateSnapshot(
            status=AccountAuthStatus.VERIFIED,
            account_id="me",
            username="me",
        )
    def state(self):
        return self._snapshot
    @property
    def account_id(self):
        return "me"
    def authenticated_client(self):
        return SimpleNamespace(token="test-token")
    def subscribe(self, listener):
        return lambda: None
    def subscribe_events(self, listener):
        return lambda: None

started = threading.Event()

class Api:
    async def list_challenges(self, *, force_refresh=False):
        started.set()
        await asyncio.sleep(30)
        raise AssertionError("the pending refresh must be cancelled")

repository = ChallengesRepository(
    Account(),
    None,
    executor=lambda work, name: None,
    dispatch=None,
    wall_clock=lambda: 0.0,
    runtime=runtime,
    async_api_factory=lambda token, account_id: Api(),
)
repository.refresh(force=True)
started.wait(30)
# Let the refresh reach its await, then exit while it is still in flight.
time.sleep(0.2)
report = runtime.shutdown(2.0)
print("RESULT:" + json.dumps({
    "started": started.is_set(),
    "in_flight": repository.snapshot().refresh_in_progress,
    "clean": report.clean,
    "loop_exited": report.loop_thread_exited,
    "survivors": len(report.survivors),
    "threads": [t.name for t in threading.enumerate()],
}))
"""


COMPLETED_GAMES_BATCH_SYNC = """
import asyncio, json, threading, time
from types import SimpleNamespace
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
    AccountAuthStatus,
    AccountStateSnapshot,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.repositories import (
    CompletedGamesRepository,
)

runtime = ApplicationRuntime(name="ExitProbeRuntime")
runtime.start()

class Account:
    def __init__(self):
        self._snapshot = AccountStateSnapshot(
            status=AccountAuthStatus.VERIFIED,
            account_id="me",
            username="me",
        )
    def state(self):
        return self._snapshot
    @property
    def account_id(self):
        return "me"
    def authenticated_client(self):
        return SimpleNamespace(token="test-token")
    def subscribe(self, listener):
        return lambda: None
    def subscribe_events(self, listener):
        return lambda: None

class Store:
    def get_game_sync_cursor(self, account_id):
        return None
    def query_completed_games(self, account_id):
        return ()

started = threading.Event()

class History:
    async def iter_user_game_summaries(
        self, username, *, limit=50, since_ms=None, until_ms=None,
        account_id=None, priority=None, should_stop=None,
    ):
        started.set()
        await asyncio.sleep(30)
        raise AssertionError("the pending batch must be cancelled")
    async def fetch_game_summary(self, *args, **kwargs):
        raise AssertionError("no game-finish lookup is expected")

repository = CompletedGamesRepository(
    Account(),
    Store(),
    None,
    executor=lambda work, name: None,
    dispatch=None,
    wall_clock=lambda: 0.0,
    runtime=runtime,
    async_history_factory=lambda token, account_id: History(),
)
repository.refresh_recent(force=True)
started.wait(30)
# Let the batch reach its await, then exit while the stream is still open.
time.sleep(0.2)
report = runtime.shutdown(2.0)
print("RESULT:" + json.dumps({
    "started": started.is_set(),
    "in_flight": repository.snapshot().refresh_in_progress,
    "clean": report.clean,
    "loop_exited": report.loop_thread_exited,
    "survivors": len(report.survivors),
    "threads": [t.name for t in threading.enumerate()],
}))
"""


def test_redb_store_process_exits_cleanly(tmp_path):
	result = _parse_result(_run_child(REDB_STORE, str(tmp_path / "cache.redb")))
	assert result["backend"] == "redb", result
	assert result["persistent"] is True, result
	assert result["degraded"] is None, result
	assert result["stored"] is True, result
	assert all(not name.startswith("ChessBeacon") for name in result["threads"]), result["threads"]


def test_account_event_monitoring_process_exits_cleanly():
	httpd = ThreadingHTTPServer(("127.0.0.1", 0), _SilentHandler)
	httpd.daemon_threads = True
	server_thread = threading.Thread(target=httpd.serve_forever, name="ExitTestServer", daemon=True)
	server_thread.start()
	host, port = httpd.server_address[:2]
	began = time.monotonic()
	try:
		completed = _run_child(ACCOUNT_EVENT_STREAM, f"http://{host}:{port}")
	finally:
		httpd.shutdown()
		httpd.server_close()
		server_thread.join(timeout=5.0)
	elapsed = time.monotonic() - began

	result = _parse_result(completed)
	assert result["connected"] is True, result
	assert result["state"] == "closed", result
	assert result["clean"] is True, result
	assert result["loop_exited"] is True
	assert result["survivors"] == 0
	assert all("ExitProbeRuntime" not in name for name in result["threads"]), result["threads"]
	assert elapsed < 60.0, f"child took {elapsed:.1f}s to exit"


def test_an_active_repository_sync_does_not_delay_process_exit():
	result = _parse_result(_run_child(ACTIVE_REPOSITORY_SYNC))
	assert result["started"] is True, result
	# The runtime cancels the in-flight refresh during shutdown, so the process
	# exits without waiting for the (deliberately endless) request.
	assert result["clean"] is True, result
	assert result["loop_exited"] is True
	assert result["survivors"] == 0
	assert all("ExitProbeRuntime" not in name for name in result["threads"]), result["threads"]


BROADCAST_INDEX_SYNC = """
import asyncio, json, threading, time
from types import SimpleNamespace
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.repositories import BroadcastRepository

runtime = ApplicationRuntime(name="ExitProbeRuntime")
runtime.start()

class Store:
    def load_broadcast_index(self, *, namespace, dataset_key):
        return None
    def save_broadcast_index(self, **kwargs):
        raise AssertionError("a cancelled index refresh must not persist")

started = threading.Event()

class Index:
    async def list_official(self, *, force_refresh=False, priority=None):
        started.set()
        await asyncio.sleep(30)
        raise AssertionError("the pending index refresh must be cancelled")

repository = BroadcastRepository(
    SimpleNamespace(account_id="me"),
    Store(),
    SimpleNamespace(public_client=object()),
    executor=lambda work, name: None,
    dispatch=None,
    wall_clock=lambda: 0.0,
    runtime=runtime,
    async_index_factory=lambda: Index(),
)
repository.refresh_official_index(force=True)
started.wait(30)
# Let the read reach its await, then exit while the index read is still open.
time.sleep(0.2)
report = runtime.shutdown(2.0)
print("RESULT:" + json.dumps({
    "started": started.is_set(),
    "in_flight": repository.official_index_snapshot().refresh_in_progress,
    "clean": report.clean,
    "loop_exited": report.loop_thread_exited,
    "survivors": len(report.survivors),
    "threads": [t.name for t in threading.enumerate()],
}))
"""


def test_an_active_completed_games_batch_does_not_delay_process_exit():
	result = _parse_result(_run_child(COMPLETED_GAMES_BATCH_SYNC))
	assert result["started"] is True, result
	# The cancelled batch persists nothing and clears "refreshing"; the process
	# exits without waiting for the deliberately endless stream.
	assert result["clean"] is True, result
	assert result["loop_exited"] is True
	assert result["survivors"] == 0
	assert all("ExitProbeRuntime" not in name for name in result["threads"]), result["threads"]


def test_an_active_broadcast_index_refresh_does_not_delay_process_exit():
	result = _parse_result(_run_child(BROADCAST_INDEX_SYNC))
	assert result["started"] is True, result
	# The cancelled index read withdraws "refreshing" and writes nothing.
	assert result["clean"] is True, result
	assert result["loop_exited"] is True
	assert result["survivors"] == 0
	assert all("ExitProbeRuntime" not in name for name in result["threads"]), result["threads"]


def test_platform_lifecycle_process_exits_cleanly():
	result = _parse_result(_run_child(PLATFORM_LIFECYCLE))
	assert result["clean"] is True, result
	assert result["loop_exited"] is True
	assert result["survivors"] == 0
	# The two blocking contexts the platform created are gone with the process.
	assert "ChessBeacon database" not in result["threads"], result["threads"]
	assert "ChessBeacon credentials" not in result["threads"], result["threads"]


PENDING_BLOCKING_WORK = """
import asyncio, json, threading, time
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime

runtime = ApplicationRuntime(name="ExitProbeRuntime")
runtime.start()
worker = runtime.blocking_worker("ChessBeacon database", capacity=4)
release = threading.Event()
started = threading.Event()
finished = []

def slow(index):
    started.set()
    release.wait(30.0)
    finished.append(index)

async def scenario():
    await asyncio.gather(*[worker.run(slow, index) for index in range(3)])

runtime.submit(scenario, name="queue-blocking-work", owner="exit-probe")
started.wait(30)
# Let the first call reach the native wait and the other two queue behind it,
# then release and wait for the queue to drain. The scenario task is still
# awaiting the gather, so shutdown still has live work to cancel.
time.sleep(0.2)
release.set()
deadline = time.time() + 10
while time.time() < deadline and len(finished) < 3:
    time.sleep(0.01)
# A loaded machine can make the loop wait tens of milliseconds for the drain, so
# this case uses the same generous deadline as the other exit probes rather than
# turning a scheduling delay into a failure.
report = runtime.shutdown(10.0)
print("RESULT:" + json.dumps({
    "started": started.is_set(),
    "finished": finished,
    "clean": report.clean,
    "loop_exited": report.loop_thread_exited,
    "survivors": len(report.survivors),
    "worker_closed": worker.stats().closed,
    "worker_pending": worker.stats().inflight,
    "threads": [t.name for t in threading.enumerate()],
}))
"""


def test_pending_blocking_work_does_not_delay_process_exit():
	result = _parse_result(_run_child(PENDING_BLOCKING_WORK))
	assert result["started"] is True, result
	# Every queued call ran, in submission order, before the worker exited: the
	# drain is real, so the store can be closed afterwards without a
	# use-after-close, and the process still exits without a surviving thread.
	assert result["finished"] == [0, 1, 2], result
	assert result["worker_closed"] is True, result
	assert result["worker_pending"] == 0, result
	assert result["clean"] is True, result
	assert result["loop_exited"] is True
	assert result["survivors"] == 0
	assert "ChessBeacon database" not in result["threads"], result["threads"]


FAILED_HOOK_EXIT = """
import json, threading
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime

runtime = ApplicationRuntime(name="ExitHookFailRuntime")
runtime.start(wait=True)
runtime.add_shutdown_hook("failing-hook", lambda: (_ for _ in ()).throw(RuntimeError("hook failed")))
report = runtime.shutdown(2.0)
print("RESULT:" + json.dumps({
    "clean": report.clean,
    "loop_exited": report.loop_thread_exited,
    "hook_failed": any(h.name == "failing-hook" and not h.ok for h in report.hook_results),
    "threads": [t.name for t in threading.enumerate()],
}))
"""


ASYNC_FINALLY_AND_RELOAD_EXIT = """
import asyncio, json, threading
from globalPlugins.accessibleLichess.accessible_lichess.application import lifecycle
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime

lifecycle.begin_application_generation()
runtime = ApplicationRuntime(name="ExitReloadRuntime")
runtime.start(wait=True)
finalized = []
entered = threading.Event()

async def with_cleanup():
    entered.set()
    try:
        await asyncio.sleep(30.0)
    finally:
        finalized.append("done")

runtime.submit(with_cleanup, name="cleanup-coro", owner="exit-probe")
assert entered.wait(2.0) is True
report1 = runtime.shutdown(2.0)

lifecycle.begin_application_generation()
runtime.start(wait=True)
gen2_done = threading.Event()

async def gen2_ping():
    gen2_done.set()

runtime.submit(gen2_ping, name="gen2-ping", owner="exit-probe")
assert gen2_done.wait(2.0) is True
report2 = runtime.shutdown(2.0)

print("RESULT:" + json.dumps({
    "finalized": finalized,
    "clean1": report1.clean,
    "clean2": report2.clean,
    "threads": [t.name for t in threading.enumerate()],
}))
"""


def test_failed_shutdown_hook_reports_incomplete_cleanly_at_exit():
	result = _parse_result(_run_child(FAILED_HOOK_EXIT))
	assert result["clean"] is False
	assert result["loop_exited"] is True
	assert result["hook_failed"] is True
	assert all("ExitHookFailRuntime" not in name for name in result["threads"])


def test_async_finally_and_runtime_reload_exit_cleanly():
	result = _parse_result(_run_child(ASYNC_FINALLY_AND_RELOAD_EXIT))
	assert result["finalized"] == ["done"]
	assert result["clean1"] is True
	assert result["clean2"] is True
	assert all("ExitReloadRuntime" not in name for name in result["threads"])


