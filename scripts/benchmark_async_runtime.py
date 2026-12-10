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

from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
	ApplicationRuntime,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_client import AsyncLichessClient
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_tournament_watch import (
	AsyncLichessTournamentClient,
	AsyncTournamentDiscoveryService,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_transport import (
	AsyncLichessTransport,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.cache import LichessDataCache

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
		body = _TOURNAMENT_BODY if target == b"/api/tournament" else _JSON_BODY
		writer.write(
			b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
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

	server = _LoopbackServer().start()
	try:
		results.update(_network_benchmark(runtime, server.port))
		results.update(_discovery_benchmark(runtime, server.port))
		results.update(_scheduler_benchmark(runtime, server.port))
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
