"""Measure the asynchronous runtime against the numbers the migration claims.

Run from the repository root::

	python scripts/benchmark_async_runtime.py

It prints a table and writes ``%TEMP%\\cb_async_benchmark.json``. Everything is
measured, not estimated: per-submission dispatch latency, task throughput,
loopback HTTP request latency, cancellation latency of a *silent* stream,
Arena discovery index latency and quiet-game-stream cancellation, shutdown
duration, thread counts before/after and (when ``psutil`` is available)
resident-memory growth. The package size is read from the built add-on if one
exists.

This is a developer tool; it never imports NVDA and never touches the add-on's
runtime singleton (it creates its own).
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ADDON_ROOT = REPO_ROOT / "addon" / "globalPlugins" / "accessibleLichess"
VENDOR_ROOT = ADDON_ROOT / "vendor"

for _path in (str(REPO_ROOT), str(REPO_ROOT / "addon"), str(ADDON_ROOT), str(VENDOR_ROOT)):
	if _path not in sys.path:
		sys.path.insert(0, _path)

from globalPlugins.accessibleLichess.accessible_lichess.application.blocking import (
	BlockingContexts,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_browser import (
	BroadcastAccountState,
	BroadcastBrowserController,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.operations import (
	OperationCoordinator,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
	ApplicationRuntime,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_client import (
	AsyncAuthenticatedLichessClient,
	AsyncLichessClient,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_tournament_watch import (
	AsyncLichessTournamentClient,
	AsyncTournamentDiscoveryService,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_transport import (
	AsyncLichessTransport,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import (
	AsyncLichessBroadcastClient,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.cache import LichessDataCache
from globalPlugins.accessibleLichess.accessible_lichess.lichess.game_history import (
	AsyncLichessGameExport,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.repositories import (
	BroadcastRepository,
	GameExportRepository,
)

RESULT_PATH = Path(os.environ.get("TEMP") or os.environ.get("TMP") or ".") / "cb_async_benchmark.json"

_JSON_BODY = b'{"ok": true}'
_TOURNAMENT_BODY = (
	b'{"started": [{"id": "abcd1234", "fullName": "Benchmark Arena", '
	b'"variant": {"name": "Standard"}, "nbPlayers": 8, '
	b'"clock": {"limit": 3, "increment": 0}}]}'
)
_STREAM_HEAD = (
	b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\nTransfer-Encoding: chunked\r\n\r\n"
)
_PGN_BODY = (
	b'[Event "Benchmark"]\n[Site "https://lichess.org/game0001"]\n'
	b'[White "Me"]\n[Black "Opponent"]\n[Result "1-0"]\n\n1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 1-0\n'
)
_BROADCAST_NDJSON = (
	b'{"tour": {"id": "abcd1234", "name": "Benchmark Broadcast", "slug": "bench", '
	b'"url": "https://lichess.org/broadcast/bench/abcd1234", "description": "bench"}, '
	b'"rounds": [], "defaultRoundId": null}\n'
)
_BROADCAST_ROUND_BODY = (
	b'{"round": {"id": "round001", "name": "Round 1", "slug": "round-1", '
	b'"url": "https://lichess.org/broadcast/bench/round-1/round001", "ongoing": true}, '
	b'"games": [{"id": "game0001", "name": "A - B", "status": "*", '
	b'"players": [{"name": "A"}, {"name": "B"}]}]}'
)
_BROADCAST_TOURNAMENT_BODY = (
	b'{"tour": {"id": "abcd1234", "name": "Benchmark Broadcast", "slug": "bench", '
	b'"url": "https://lichess.org/broadcast/bench/abcd1234", "dates": [1767225600000]}, '
	b'"rounds": [{"id": "round001", "name": "Round 1", "slug": "round-1", '
	b'"url": "https://lichess.org/broadcast/bench/round-1/round001", "ongoing": true}], '
	b'"defaultRoundId": "round001"}'
)
_BROADCAST_SEARCH_BODY = (
	b'{"currentPage": 1, "maxPerPage": 15, "previousPage": null, "nextPage": null, '
	b'"currentPageResults": [{"tour": {"id": "abcd1234", '
	b'"name": "Benchmark Broadcast", "url": "https://lichess.org/broadcast/bench/abcd1234"}, '
	b'"round": null}]}'
)
_BROADCAST_ROUND_PGN_BODY = (
	b'[Event "Round 1"]\n'
	b'[Site "https://lichess.org/broadcast/bench/round-1/round001/game0001"]\n'
	b'[White "A"]\n[Black "B"]\n\n1. e4 e5 *\n'
)


def _rss_bytes() -> int | None:
	try:
		import psutil  # type: ignore[import-not-found]
	except ImportError:
		return None
	return psutil.Process().memory_info().rss


def _percentile(values: list[float], fraction: float) -> float:
	ordered = sorted(values)
	index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
	return ordered[index]


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
	try:
		request_line = await reader.readline()
		while True:
			line = await reader.readline()
			if line in (b"\r\n", b"\n", b""):
				break
		target = request_line.split(b" ")[1] if b" " in request_line else b"/"
		if target.startswith((b"/silent", b"/api/tournament/")):
			writer.write(_STREAM_HEAD)
			await writer.drain()
			while await reader.read(1024):
				pass
			return
		if target.startswith(b"/game/export/"):
			body = _PGN_BODY
			content_type = b"application/x-chess-pgn"
		elif target.startswith(b"/api/broadcast/round/"):
			body = _BROADCAST_ROUND_PGN_BODY
			content_type = b"application/x-chess-pgn"
		elif target.startswith(b"/api/broadcast/-/-/"):
			body = _BROADCAST_ROUND_BODY
			content_type = b"application/json"
		elif target.startswith(b"/api/broadcast/search"):
			body = _BROADCAST_SEARCH_BODY
			content_type = b"application/json"
		elif target.startswith(b"/api/broadcast/"):
			body = _BROADCAST_TOURNAMENT_BODY
			content_type = b"application/json"
		elif target.startswith(b"/api/broadcast"):
			body = _BROADCAST_NDJSON
			content_type = b"application/x-ndjson"
		else:
			body = _TOURNAMENT_BODY if target == b"/api/tournament" else _JSON_BODY
			content_type = b"application/json"
		writer.write(
			b"HTTP/1.1 200 OK\r\nContent-Type: "
			+ content_type
			+ b"\r\nContent-Length: "
			+ str(len(body)).encode()
			+ b"\r\nConnection: close\r\n\r\n"
			+ body
		)
		await writer.drain()
	finally:
		writer.close()
		try:
			await writer.wait_closed()
		except (ConnectionResetError, OSError):
			pass


class _LoopbackServer:
	"""A throwaway HTTP server on its own loop thread."""

	def __init__(self) -> None:
		self._loop = asyncio.new_event_loop()
		self._ready = threading.Event()
		self._server: asyncio.AbstractServer | None = None
		self.port = 0
		self._thread = threading.Thread(target=self._run, name="BenchmarkLoopback", daemon=True)

	def start(self) -> _LoopbackServer:
		self._thread.start()
		self._ready.wait(10)
		return self

	def _run(self) -> None:
		asyncio.set_event_loop(self._loop)
		self._loop.run_until_complete(self._setup())
		self._loop.run_forever()
		try:
			pending = [task for task in asyncio.all_tasks(self._loop) if not task.done()]
			for task in pending:
				task.cancel()
			if pending:
				self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
		finally:
			self._loop.close()

	async def _setup(self) -> None:
		self._server = await asyncio.start_server(_serve, "127.0.0.1", 0)
		self.port = self._server.sockets[0].getsockname()[1]
		self._ready.set()

	async def _shutdown(self) -> None:
		if self._server is not None:
			self._server.close()
			await self._server.wait_closed()
		pending = [
			task
			for task in asyncio.all_tasks()
			if task is not asyncio.current_task() and not task.done()
		]
		for task in pending:
			task.cancel()
		if pending:
			await asyncio.gather(*pending, return_exceptions=True)

	def stop(self) -> None:
		if self._thread.is_alive():
			try:
				asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop).result(timeout=5.0)
			except Exception as error:  # noqa: BLE001 - a benchmark server must never fail the run
				print(f"loopback server shutdown warning: {error}", file=sys.stderr)
			self._loop.call_soon_threadsafe(self._loop.stop)
			self._thread.join(5.0)


def _dispatch_benchmark(runtime: ApplicationRuntime) -> dict[str, object]:
	latencies: list[float] = []
	lock = threading.Lock()

	for _ in range(100):
		submitted = time.perf_counter()

		async def coroutine(submitted_at: float = submitted) -> None:
			observed = (time.perf_counter() - submitted_at) * 1000
			with lock:
				latencies.append(observed)

		runtime.submit(coroutine, name="bench-dispatch", owner="benchmark")

	# Wait for the loop to be idle rather than for a counter: submissions and
	# task completions interleave, so a "pending reached zero" event can fire
	# while tasks are still being submitted.
	if not runtime.wait_for_idle(30):
		raise RuntimeError("dispatch benchmark did not finish")
	return {
		"count": len(latencies),
		"p50": round(statistics.median(latencies), 3),
		"p95": round(_percentile(latencies, 0.95), 3),
		"max": round(max(latencies), 3),
	}


def _throughput_benchmark(runtime: ApplicationRuntime) -> dict[str, object]:
	async def sleeper() -> None:
		await asyncio.sleep(0.005)

	started = time.perf_counter()
	for _ in range(200):
		runtime.submit(sleeper, name="bench-throughput", owner="benchmark")
	if not runtime.wait_for_idle(30):
		raise RuntimeError("throughput benchmark did not finish")
	return {"tasks": 200, "wall_ms": round((time.perf_counter() - started) * 1000, 2)}


async def _wait_until(predicate, timeout: float = 30.0) -> bool:
	"""Spin the loop until ``predicate`` holds, without timer granularity.

	``asyncio.sleep(0.001)`` on Windows waits for the next default timer tick
	(~15.6 ms), which would swamp the sub-millisecond latency being measured.
	``sleep(0)`` yields to ready callbacks only, so the loop stays responsive and
	the measurement keeps microsecond resolution.
	"""
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		await asyncio.sleep(0)
	return False


def _discovery_benchmark(runtime: ApplicationRuntime, port: int) -> dict[str, object]:
	"""Measure the Arena discovery service end to end over loopback."""
	results: dict[str, object] = {}
	finished = threading.Event()

	async def scenario() -> None:
		transport = AsyncLichessTransport(base_url=f"http://127.0.0.1:{port}", read_timeout=300.0)
		service = AsyncTournamentDiscoveryService(
			AsyncLichessTournamentClient(
				AsyncLichessClient(transport),
				cache=LichessDataCache(),
			),
			runtime,
		)

		async def wait_for_event(kind: str, timeout: float = 30.0) -> bool:
			def seen() -> bool:
				return any(event.kind == kind for event in service.drain_events())

			return await _wait_until(seen, timeout=timeout)

		try:
			index_latencies: list[float] = []
			for _ in range(5):
				service.drain_events()
				began = time.perf_counter()
				# force_refresh keeps every iteration on the network path.
				service.refresh_tournaments(force_refresh=True)
				if not await wait_for_event("tournaments_complete"):
					raise RuntimeError("arena index benchmark did not publish a result")
				index_latencies.append((time.perf_counter() - began) * 1000)
			results["arena_index_ms"] = {
				"count": len(index_latencies),
				"p50": round(statistics.median(index_latencies), 2),
				"max": round(max(index_latencies), 2),
			}

			cancel_latencies: list[float] = []
			for _ in range(5):
				service.refresh_games("abcd1234")
				# Let the stream connect so cancellation is measured against a quiet,
				# open response rather than against a pending connection.
				await asyncio.sleep(0.15)
				if service.pending_requests != 1:
					raise RuntimeError("the benchmark games request did not stay open")
				began = time.perf_counter()
				service.cancel_games()
				if not await _wait_until(lambda: service.pending_requests == 0, timeout=10):
					raise RuntimeError("the benchmark games request did not cancel")
				cancel_latencies.append((time.perf_counter() - began) * 1000)
			results["arena_games_cancel_ms"] = {
				"count": len(cancel_latencies),
				"p50": round(statistics.median(cancel_latencies), 2),
				"max": round(max(cancel_latencies), 2),
			}
			results["arena_events_dropped"] = service.dropped_events
		finally:
			service.close()
			await transport.aclose()
			finished.set()

	runtime.submit(scenario, name="bench-discovery", owner="benchmark")
	if not finished.wait(90):
		raise RuntimeError("discovery benchmark did not finish")
	return results


def _scheduler_benchmark(runtime: ApplicationRuntime, port: int) -> dict[str, object]:
	"""Measure the coroutine request scheduler end to end over loopback."""
	results: dict[str, object] = {}
	finished = threading.Event()

	async def scenario() -> None:
		from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_gateway import (
			AsyncLichessApiGateway,
		)
		from globalPlugins.accessibleLichess.accessible_lichess.lichess.gateway import RequestIdentity

		transport = AsyncLichessTransport(base_url=f"http://127.0.0.1:{port}", read_timeout=300.0)
		client = AsyncLichessClient(transport)
		gateway = AsyncLichessApiGateway(runtime, max_concurrent_finite=1)
		gateway.start()
		identity = RequestIdentity(
			method="GET",
			endpoint="/json",
			accept="application/json",
			account_partition="public",
			auth_partition="public",
			semantics="read",
		)

		async def read() -> str:
			return await client.get_text("/json", accept="application/json")

		try:
			latencies: list[float] = []
			for _ in range(10):
				began = time.perf_counter()
				await gateway.execute(identity, read)
				latencies.append((time.perf_counter() - began) * 1000)
			results["scheduled_request_ms"] = {
				"count": len(latencies),
				"p50": round(statistics.median(latencies), 2),
				"p95": round(_percentile(latencies, 0.95), 2),
			}

			before = int(gateway.metrics()["network_requests"])  # type: ignore[arg-type]
			await asyncio.gather(*(gateway.execute(identity, read) for _ in range(10)))
			after = int(gateway.metrics()["network_requests"])  # type: ignore[arg-type]
			results["deduplicated_reads"] = {
				"submitted": 10,
				"wire_requests": after - before,
				"deduplicated": gateway.metrics()["deduplicated_requests"],
			}
		finally:
			await gateway.aclose()
			await transport.aclose()
			finished.set()

	runtime.submit(scenario, name="bench-scheduler", owner="benchmark")
	if not finished.wait(60):
		raise RuntimeError("scheduler benchmark did not finish")
	return results


def _repository_paths_benchmark(runtime: ApplicationRuntime, port: int) -> dict[str, object]:
	"""Measure the migrated repository paths end to end over loopback.

	Both numbers are "submit/refresh to published result", which is what the UI
	actually experiences: the PGN export completes inside a coroutine, and the
	broadcast index is published to its listeners.
	"""
	results: dict[str, object] = {}
	finished = threading.Event()

	class BenchStore:
		def get_game_pgn(self, game_id, *, account_id=None):
			return None

		def save_game_pgn(self, game_id, pgn, *, account_id=None):
			return None

		def load_broadcast_index(self, *, namespace, dataset_key):
			return None

		def save_broadcast_index(self, **kwargs):
			return None

	async def scenario() -> None:
		from types import SimpleNamespace

		transport = AsyncLichessTransport(base_url=f"http://127.0.0.1:{port}", read_timeout=300.0)
		public_client = AsyncLichessClient(transport)
		store = BenchStore()
		# The production composition: store work runs on the owned database
		# context, never on the loop and never on the default executor.
		database = runtime.blocking_worker("ChessBeacon benchmark store", capacity=8)
		blocking = BlockingContexts(database=database)
		try:
			exports = GameExportRepository(
				SimpleNamespace(authenticated_client=lambda: None),
				store,
				SimpleNamespace(public_client=object()),
				clock=time.perf_counter,
				runtime=runtime,
				blocking=blocking,
				async_client_factory=lambda token, account_id: AsyncLichessGameExport(public_client),
			)
			export_latencies: list[float] = []
			for index in range(5):
				began = time.perf_counter()
				pgn = await exports.fetch_pgn_async(f"game{index:04d}", force_refresh=True)
				export_latencies.append((time.perf_counter() - began) * 1000)
				if not pgn.startswith("[Event"):
					raise RuntimeError("loopback PGN export returned an unexpected body")
			results["pgn_export_ms"] = {
				"count": len(export_latencies),
				"p50": round(statistics.median(export_latencies), 2),
				"max": round(max(export_latencies), 2),
			}

			broadcasts = BroadcastRepository(
				SimpleNamespace(account_id=None),
				store,
				SimpleNamespace(public_client=object()),
				executor=lambda work, name: None,
				dispatch=None,
				wall_clock=time.perf_counter,
				runtime=runtime,
				blocking=blocking,
				async_index_factory=lambda: AsyncLichessBroadcastClient(public_client),
			)
			index_latencies: list[float] = []
			for _ in range(5):
				published: asyncio.Future = asyncio.get_running_loop().create_future()

				def on_index(snapshot, published=published) -> None:
					# The refresh publishes an in-progress snapshot first; the number
					# we want is "ask -> result", so only the settled one counts.
					if not published.done() and not snapshot.refresh_in_progress:
						published.set_result(time.perf_counter())

				unsubscribe = broadcasts.subscribe_official_index(on_index)
				began = time.perf_counter()
				broadcasts.refresh_official_index(force=True)
				completed_at = await asyncio.wait_for(published, 10)
				unsubscribe()
				index_latencies.append((completed_at - began) * 1000)
			results["broadcast_index_ms"] = {
				"count": len(index_latencies),
				"p50": round(statistics.median(index_latencies), 2),
				"max": round(max(index_latencies), 2),
			}
			broadcasts.close()
		finally:
			await database.aclose()
			await transport.aclose()
			finished.set()

	runtime.submit(scenario, name="bench-repositories", owner="benchmark")
	if not finished.wait(60):
		raise RuntimeError("repository benchmark did not finish")
	return results


def _network_benchmark(runtime: ApplicationRuntime, port: int) -> dict[str, object]:
	results: dict[str, object] = {}
	finished = threading.Event()

	async def scenarios() -> None:
		transport = AsyncLichessTransport(base_url=f"http://127.0.0.1:{port}", read_timeout=300.0)
		try:
			latencies: list[float] = []
			for _ in range(20):
				began = time.perf_counter()
				response = await transport.request("GET", "/json")
				latencies.append((time.perf_counter() - began) * 1000)
				if response.status_code != 200:
					raise RuntimeError(f"loopback request failed with {response.status_code}")
			results["http_request_ms"] = {
				"count": len(latencies),
				"p50": round(statistics.median(latencies), 3),
				"p95": round(_percentile(latencies, 0.95), 3),
			}

			cancellations: list[float] = []
			for _ in range(5):
				async def consume() -> None:
					async for _line in transport.stream_lines("GET", "/silent"):
						pass

				task = asyncio.create_task(consume(), name="bench-silent")
				await asyncio.sleep(0.05)
				began = time.perf_counter()
				task.cancel()
				try:
					await task
				except asyncio.CancelledError:
					pass
				cancellations.append((time.perf_counter() - began) * 1000)
			results["silent_stream_cancel_ms"] = {
				"count": len(cancellations),
				"p50": round(statistics.median(cancellations), 3),
				"max": round(max(cancellations), 3),
			}
		finally:
			await transport.aclose()
			finished.set()

	runtime.submit(scenarios, name="bench-network", owner="benchmark")
	if not finished.wait(60):
		raise RuntimeError("network benchmark did not finish")
	return results


def _blocking_context_benchmark(runtime: ApplicationRuntime) -> dict[str, object]:
	"""Measure the owned synchronous context the coroutine paths now use.

	The number that matters is "await worker.run(...) to result", which includes
	the hop to the worker thread and the delivery back to the loop. The close
	number is the drain-plus-exit time, because that is what shutdown waits for
	before the persistent store is allowed to close.
	"""
	results: dict[str, object] = {}
	finished = threading.Event()

	async def scenario() -> None:
		worker = runtime.blocking_worker("ChessBeacon benchmark database", capacity=8)
		try:
			latencies: list[float] = []
			for _ in range(100):
				began = time.perf_counter()
				await worker.run(lambda: None)
				latencies.append((time.perf_counter() - began) * 1000)
			results["blocking_call_ms"] = {
				"count": len(latencies),
				"p50": round(statistics.median(latencies), 3),
				"p95": round(_percentile(latencies, 0.95), 3),
				"max": round(max(latencies), 3),
			}
			results["blocking_thread_is_not_the_loop"] = (
				await worker.run(threading.current_thread)
			).name != threading.current_thread().name
			began = time.perf_counter()
			await worker.aclose()
			results["blocking_close_ms"] = round((time.perf_counter() - began) * 1000, 3)
			stats = worker.stats()
			results["blocking_completed"] = stats.completed
			results["blocking_failed"] = stats.failed
			results["blocking_closed"] = stats.closed
		finally:
			finished.set()

	runtime.submit(scenario, name="bench-blocking-context", owner="benchmark")
	if not finished.wait(60):
		raise RuntimeError("blocking context benchmark did not finish")
	return results


def _broadcast_browser_benchmark(runtime: ApplicationRuntime, port: int) -> dict[str, object]:
	"""Measure the browser's discovery reads as runtime tasks.

	Every number is "ask -> result" over loopback, which is what the dialog
	experiences: the detail read, the round PGN read, and the whole
	submit-to-completion path through the controller (task hop plus dispatch).
	"""
	results: dict[str, object] = {}
	finished = threading.Event()

	async def scenario() -> None:
		transport = AsyncLichessTransport(base_url=f"http://127.0.0.1:{port}", read_timeout=300.0)

		client = AsyncLichessBroadcastClient(
			AsyncLichessClient(transport),
			authenticated_client=AsyncAuthenticatedLichessClient(transport, "bench-token"),
			cache=LichessDataCache(capacity=16),
			account_id="bench",
		)
		try:
			for name, call in (
				("broadcast_round_detail_ms", lambda: client.get_round("round001", force_refresh=True)),
				("broadcast_round_pgn_ms", lambda: client.get_round_pgn("round001", force_refresh=True)),
				("broadcast_search_ms", lambda: client.search("bench", force_refresh=True)),
			):
				latencies: list[float] = []
				for _ in range(5):
					began = time.perf_counter()
					await call()
					latencies.append((time.perf_counter() - began) * 1000)
				results[name] = {
					"count": len(latencies),
					"p50": round(statistics.median(latencies), 2),
					"max": round(max(latencies), 2),
				}

			# The dialog's own path: submit -> task -> dispatch -> completion.
			controller = BroadcastBrowserController(
				client,
				OperationCoordinator("benchmark-broadcast-browser"),
				account=_bench_account_state(),
				runtime=runtime,
				dispatch=lambda callback: callback(),
				async_discovery_factory=lambda _client, _account_id: client,
			)
			loop = asyncio.get_running_loop()

			async def measure(round_ids: list[str]) -> list[float]:
				latencies: list[float] = []
				for round_id in round_ids:
					done: asyncio.Future[float] = loop.create_future()

					def complete(_result, error, done=done) -> None:
						if error is None and not done.done():
							done.set_result(time.perf_counter())

					began = time.perf_counter()
					if controller.submit_round_load(round_id, complete) is None:
						raise RuntimeError("the benchmark controller could not submit a read")
					await asyncio.wait_for(done, 10)
					latencies.append((done.result() - began) * 1000)
				return latencies

			try:
				# Unique ids hit the wire; the repeated id is served from the shared
				# memory cache, which is the latency a returning user sees.
				uncached = [f"round{index:03d}" for index in range(1, 6)]
				for key, round_ids in (
					("broadcast_browser_uncached_ms", uncached),
					("broadcast_browser_cached_ms", ["round000"] * 6),
				):
					latencies = await measure(round_ids)
					results[key] = {
						"count": len(latencies),
						"p50": round(statistics.median(latencies), 2),
						"max": round(max(latencies), 2),
					}
			finally:
				controller.close()
		finally:
			await transport.aclose()
			finished.set()

	runtime.submit(scenario, name="bench-broadcast-browser", owner="benchmark")
	if not finished.wait(60):
		raise RuntimeError("broadcast browser benchmark did not finish")
	return results


def _bench_account_state() -> BroadcastAccountState:
	from types import SimpleNamespace

	return BroadcastAccountState(account_id="bench", client=SimpleNamespace(token="bench-token"))


def run_benchmark() -> dict[str, object]:
	results: dict[str, object] = {}
	threads_before = threading.active_count()
	rss_before = _rss_bytes()

	started = time.perf_counter()
	runtime = ApplicationRuntime(name="ChessBeaconBenchmarkRuntime")
	runtime.start()
	results["runtime_start_ms"] = round((time.perf_counter() - started) * 1000, 2)
	results["runtime_threads_alive"] = sum(
		1 for thread in threading.enumerate() if thread.name.startswith("ChessBeaconBenchmarkRuntime")
	)

	results["dispatch"] = _dispatch_benchmark(runtime)
	results["throughput"] = _throughput_benchmark(runtime)
	results.update(_blocking_context_benchmark(runtime))

	server = _LoopbackServer().start()
	try:
		results.update(_network_benchmark(runtime, server.port))
		results.update(_discovery_benchmark(runtime, server.port))
		results.update(_scheduler_benchmark(runtime, server.port))
		results.update(_repository_paths_benchmark(runtime, server.port))
		results.update(_broadcast_browser_benchmark(runtime, server.port))
	finally:
		server.stop()

	async def idler() -> None:
		await asyncio.sleep(60)

	for _ in range(4):
		runtime.submit(idler, name="bench-idle", owner="benchmark")
	time.sleep(0.1)
	shutdown_started = time.perf_counter()
	report = runtime.shutdown(2.0)
	results["shutdown_ms"] = round((time.perf_counter() - shutdown_started) * 1000, 2)
	results["shutdown_clean"] = report.clean
	results["shutdown_survivors"] = len(report.survivors)
	results["shutdown_tasks_cancelled"] = report.cancelled

	results["threads_before"] = threads_before
	results["threads_after"] = threading.active_count()
	results["runtime_threads_after"] = sum(
		1 for thread in threading.enumerate() if thread.name.startswith("ChessBeaconBenchmarkRuntime")
	)
	rss_after = _rss_bytes()
	if rss_before is not None and rss_after is not None:
		results["rss_delta_mb"] = round((rss_after - rss_before) / (1024 * 1024), 2)

	packages = sorted(REPO_ROOT.glob("*.nvda-addon"))
	if packages:
		results["package_name"] = packages[0].name
		results["package_bytes"] = packages[0].stat().st_size
	return results


def main() -> int:
	results = run_benchmark()
	RESULT_PATH.write_text(json.dumps(results, indent=1), encoding="utf-8")
	print(json.dumps(results, indent=1))
	print(f"\nwritten to {RESULT_PATH}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
