"""Repeated start/stop cycles of the coroutine stream services.

The migration claims that switching activities repeatedly leaves nothing behind:
no growing task table, no accumulating threads, no abandoned sockets. This test
measures that instead of assuming it, against a real loopback server and the
real runtime.

Each cycle starts a stream service, waits until it is connected, closes it and
requires the runtime to become idle again. After every cycle the thread count
must be unchanged; after all cycles the finished-task history must be bounded.
"""

from __future__ import annotations

import asyncio
import statistics
import threading
import time

from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
	ApplicationRuntime,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_client import (
	AsyncAuthenticatedLichessClient,
	AsyncLichessClient,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_streams import (
	AsyncAccountEventService,
	AsyncBroadcastRoundStreamService,
	AsyncSpectatorStreamService,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_transport import (
	AsyncLichessTransport,
)

CYCLES = 15
_SNAPSHOT = object()
ACCOUNT_EVENT = b'{"type": "gameStart", "game": {"id": "g1"}}\n'
BROADCAST_PGN = (
	b'[Event "Round"]\n'
	b'[Site "https://lichess.org/broadcast/x/round001/game0001"]\n'
	b'[White "A"]\n[Black "B"]\n[Result "*"]\n\n'
)


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
	"""Answer, then keep the connection open and quiet until the client leaves."""
	try:
		request_line = await reader.readline()
		while True:
			line = await reader.readline()
			if line in (b"\r\n", b"\n", b""):
				break
		target = request_line.split(b" ")[1] if b" " in request_line else b"/"
		if target.startswith(b"/api/stream/broadcast"):
			writer.write(
				b"HTTP/1.1 200 OK\r\nContent-Type: application/x-chess-pgn\r\n"
				b"Transfer-Encoding: chunked\r\n\r\n"
				b"%x\r\n%s\r\n" % (len(BROADCAST_PGN), BROADCAST_PGN)
			)
		else:
			writer.write(
				b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n"
				b"Transfer-Encoding: chunked\r\n\r\n"
				b"%x\r\n%s\r\n" % (len(ACCOUNT_EVENT), ACCOUNT_EVENT)
			)
		await writer.drain()
		# Stay connected but silent: the service must be cancelled, not timed out.
		while await reader.read(1024):
			pass
	finally:
		writer.close()
		try:
			await writer.wait_closed()
		except (ConnectionResetError, OSError):
			pass


class _LoopbackServer:
	def __init__(self) -> None:
		self._loop = asyncio.new_event_loop()
		self._ready = threading.Event()
		self._server: asyncio.AbstractServer | None = None
		self.port = 0
		self._thread = threading.Thread(target=self._run, name="StabilityLoopback", daemon=True)

	def start(self) -> _LoopbackServer:
		self._thread.start()
		self._ready.wait(10)
		return self

	def _run(self) -> None:
		asyncio.set_event_loop(self._loop)
		self._loop.run_until_complete(self._setup())
		self._loop.run_forever()
		self._loop.close()

	async def _setup(self) -> None:
		server = await asyncio.start_server(_serve, "127.0.0.1", 0)
		self._server = server
		self.port = server.sockets[0].getsockname()[1]
		self._ready.set()

	async def _shutdown(self) -> None:
		self._server.close()
		await self._server.wait_closed()
		pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
		for task in pending:
			task.cancel()
		if pending:
			await asyncio.gather(*pending, return_exceptions=True)

	def stop(self) -> None:
		if self._thread.is_alive():
			try:
				asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop).result(timeout=5.0)
			except Exception as error:  # noqa: BLE001 - a test server must never fail the run
				print(f"stability server shutdown warning: {error}")
			self._loop.call_soon_threadsafe(self._loop.stop)
			self._thread.join(5.0)


class _Session:
	"""Minimal spectator session used by the spectator service."""

	game_status = "started"
	snapshot = _SNAPSHOT

	def mark_connecting(self) -> None:
		pass

	def mark_connected(self) -> None:
		pass

	def mark_reconnecting(self) -> None:
		pass

	def mark_failed(self) -> None:
		pass

	def mark_ended(self) -> None:
		pass

	def close(self) -> None:
		pass

	def apply_event(self, _event) -> bool:
		return True


def _wait_until(predicate, timeout=5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.01)
	return predicate()


def test_repeated_stream_cycles_leave_no_tasks_or_threads() -> None:
	server = _LoopbackServer().start()
	runtime = ApplicationRuntime(name="ChessBeaconStabilityRuntime")
	runtime.start()
	transport = AsyncLichessTransport(base_url=f"http://127.0.0.1:{server.port}", read_timeout=300.0)
	runtime.add_shutdown_hook("stability-transport", transport.aclose)
	authenticated = AsyncAuthenticatedLichessClient(transport, "test-token")
	public = AsyncLichessClient(transport)

	threads_before = threading.active_count()
	close_to_idle_ms: list[float] = []
	try:
		for cycle in range(CYCLES):
			account_events = AsyncAccountEventService(authenticated, runtime)
			account_events.start()
			assert _wait_until(lambda service=account_events: service.get_event(0.05) is not None), f"cycle {cycle}: no event"

			began = time.monotonic()
			account_events.close()
			assert runtime.wait_for_idle(5.0), f"cycle {cycle}: account events task survived close"
			close_to_idle_ms.append((time.monotonic() - began) * 1000)

			spectator = AsyncSpectatorStreamService(public, _Session(), "game0001", runtime)
			spectator.start()
			assert _wait_until(lambda service=spectator: service.get_snapshot(0.05) is not None), f"cycle {cycle}: no snapshot"
			spectator.close()
			assert runtime.wait_for_idle(5.0), f"cycle {cycle}: spectator task survived close"

			# The broadcast service requires a round id; the server answers any id.
			broadcast = AsyncBroadcastRoundStreamService(authenticated, "round001", runtime, retry_delay_seconds=0.01)
			broadcast.start()
			assert _wait_until(lambda service=broadcast: service.connected or service.finished), f"cycle {cycle}: no connection"
			broadcast.close(join_timeout=0)
			assert runtime.wait_for_idle(5.0), f"cycle {cycle}: broadcast task survived close"

			assert threading.active_count() <= threads_before, (
				f"cycle {cycle}: thread count grew to {threading.active_count()} from {threads_before}"
			)
	finally:
		report = runtime.shutdown(2.0)
		server.stop()

	assert report.clean is True, report.summary()
	assert report.survivors == ()
	assert threading.active_count() <= threads_before + 1, "server thread should be gone or bounded"
	assert close_to_idle_ms, "no close latency recorded"
	median = statistics.median(close_to_idle_ms)
	# This test proves that repeated cycles leave nothing behind, not that the
	# machine is fast: the real cancellation numbers come from the benchmark
	# (`docs/async_migration_report.md` §6). Under a loaded CI/desktop the median
	# can be tens of times the idle-machine figure, so the bound here is generous.
	assert median < 250.0, f"median close-to-idle took {median:.1f} ms"

	finished = len(runtime.finished_snapshot())
	print(
		f"stability: cycles={CYCLES} tasks={finished} "
		f"median_close_to_idle_ms={statistics.median(close_to_idle_ms):.2f} "
		f"max_close_to_idle_ms={max(close_to_idle_ms):.2f} threads={threading.active_count()}"
	)
	assert finished == CYCLES * 3, f"expected {CYCLES * 3} finished tasks, got {finished}"
	assert finished <= 256, "the finished-task history must stay bounded"
