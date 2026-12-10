"""Probe the *production* runtime stack inside the real NVDA process.

``scripts/nvda_asyncio_probe.py`` answers "can asyncio exist in NVDA at all?"
with the standard library. This probe answers the next question: do the classes
ChessBeacon actually ships — ``ApplicationRuntime``, its blocking contexts and
the HTTPX-based ``AsyncLichessTransport`` — start, serve and retire cleanly
inside NVDA's embedded interpreter, without installing a build?

It imports nothing from NVDA and touches no wx object. It writes a JSON report
to ``%TEMP%\\cb_runtime_probe.json`` and prints nothing, so it is safe to run
from NVDA's Python console on a background thread::

	import threading
	p = r"D:\\nvda-addons\\lichess\\scripts\\nvda_runtime_probe.py"
	src = open(p, encoding="utf-8").read()
	ns = {"__name__": "probe", "__file__": p}
	exec(compile(src, "nvda_runtime_probe", "exec"), ns)
	threading.Thread(target=ns["run_probe"], name="ChessBeaconRuntimeProbe", daemon=True).start()

The repository is located from ``__file__`` (or from ``CHESSBEACON_VENDOR``),
and its add-on paths are put *first* on ``sys.path``, so the probe exercises the
working tree rather than the installed build.
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import sys
import threading
import time
import traceback
from pathlib import Path

REPORT_PATH = Path(os.environ.get("TEMP") or os.environ.get("TMP") or ".") / "cb_runtime_probe.json"

_LOOP_THREAD_PREFIX = "ChessBeaconRuntimeProbe-"
_JSON_BODY = b'{"ok": true, "probe": "runtime"}'
_NDJSON_LINES = (b'{"type": "gameFull", "id": "probe"}\n', b'{"type": "gameState", "moves": ""}\n')
_STREAM_HEAD = (
	b"HTTP/1.1 200 OK\r\n"
	b"Content-Type: application/x-ndjson\r\n"
	b"Cache-Control: no-cache\r\n"
	b"Transfer-Encoding: chunked\r\n\r\n"
)


def _probe_paths() -> tuple[Path, Path]:
	override = os.environ.get("CHESSBEACON_VENDOR")
	if override:
		vendor = Path(override)
		repo = vendor.parents[3] if len(vendor.parents) > 3 else vendor
		return repo, vendor
	try:
		module_file = Path(__file__).resolve()
	except NameError:  # exec() without __file__
		module_file = Path.cwd() / "nvda_runtime_probe.py"
	repo = module_file.parents[1] if len(module_file.parents) > 1 else module_file.parent
	return repo, repo / "addon" / "globalPlugins" / "accessibleLichess" / "vendor"


def _prepare_imports() -> tuple[Path, Path]:
	repo, vendor = _probe_paths()
	addon = repo / "addon"
	addon_root = addon / "globalPlugins" / "accessibleLichess"
	for entry in (str(vendor), str(addon), str(addon_root)):
		if entry not in sys.path:
			sys.path.insert(0, entry)
	# Inside NVDA the add-on package is already imported. By default the probe
	# uses whatever is loaded — that is the honest question ("does the shipped
	# architecture run here?"), and it never disturbs the running plugin. Set
	# CHESSBEACON_PROBE_PREFER_REPO=1 in a developer session to force the working
	# tree instead; that drops the package from ``sys.modules`` so it re-imports
	# from this checkout.
	if os.environ.get("CHESSBEACON_PROBE_PREFER_REPO") == "1":
		for name in list(sys.modules):
			if name.startswith("globalPlugins.accessibleLichess"):
				del sys.modules[name]
	return repo, vendor


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
	try:
		request_line = await reader.readline()
		while True:
			line = await reader.readline()
			if line in (b"\r\n", b"\n", b""):
				break
		target = request_line.split(b" ")[1] if b" " in request_line else b"/"
		if target.startswith(b"/silent"):
			writer.write(_STREAM_HEAD)
			await writer.drain()
			while await reader.read(1024):
				pass
			return
		if target.startswith(b"/ndjson"):
			body = b"".join(_NDJSON_LINES)
			content_type = b"application/x-ndjson"
		else:
			body = _JSON_BODY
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


def run_probe() -> dict:
	"""Run the whole probe on the calling (background) thread and return its report."""
	report: dict = {
		"probe": "runtime",
		"python": sys.version.split()[0],
		"executable": sys.executable,
		"platform": platform.platform(),
		"threads_before": sorted(thread.name for thread in threading.enumerate()),
	}
	try:
		repo, vendor = _prepare_imports()
		report["repo"] = str(repo)
		report["vendor"] = str(vendor)
		from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
			ApplicationRuntime,
		)
		from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_transport import (
			AsyncLichessTransport,
		)

		report["module_files"] = {
			"runtime": getattr(sys.modules.get(ApplicationRuntime.__module__), "__file__", None),
			"transport": getattr(sys.modules.get(AsyncLichessTransport.__module__), "__file__", None),
		}

		started = time.perf_counter()
		runtime = ApplicationRuntime(name=_LOOP_THREAD_PREFIX.rstrip("-"))
		runtime.start()
		report["runtime_start_ms"] = round((time.perf_counter() - started) * 1000, 2)
		report["loop_class"] = type(runtime.loop).__name__ if runtime.loop is not None else None
		report["runtime_threads"] = [
			thread.name for thread in threading.enumerate()
			if thread.name.startswith(_LOOP_THREAD_PREFIX.rstrip("-"))
		]
		worker = runtime.blocking_worker("ChessBeacon probe database", capacity=2)
		report["blocking_worker"] = worker.name
		done = threading.Event()
		state: dict = {}

		async def scenario() -> None:
			server = await asyncio.start_server(_serve, "127.0.0.1", 0)
			port = server.sockets[0].getsockname()[1]
			transport = AsyncLichessTransport(
				base_url=f"http://127.0.0.1:{port}",
				read_timeout=300.0,
			)

			async def task_group_probe() -> bool:
				async with asyncio.TaskGroup() as group:
					for index in range(3):
						group.create_task(_noop(index))
				return True

			try:
				state["task_group"] = await task_group_probe()

				began = time.perf_counter()
				thread_name = await worker.run(lambda: threading.current_thread().name)
				state["blocking_thread"] = thread_name
				state["blocking_ms"] = round((time.perf_counter() - began) * 1000, 2)

				began = time.perf_counter()
				response = await transport.request("GET", "/json")
				state["http_status"] = response.status_code
				state["http_bytes"] = len(response.body)
				state["http_ms"] = round((time.perf_counter() - began) * 1000, 2)

				lines = []
				async for line in transport.stream_lines("GET", "/ndjson"):
					if line:
						lines.append(line)
				state["ndjson_lines"] = lines

				async def consume_silent() -> None:
					async for _line in transport.stream_lines("GET", "/silent"):
						pass

				task = asyncio.create_task(consume_silent(), name="probe-silent-stream")
				await asyncio.sleep(0.15)
				began = time.perf_counter()
				task.cancel()
				try:
					await task
				except asyncio.CancelledError:
					state["silent_cancelled"] = True
					state["silent_cancel_ms"] = round((time.perf_counter() - began) * 1000, 3)
			finally:
				server.close()
				await server.wait_closed()
				await transport.aclose()
				done.set()

		runtime.submit(scenario, name="probe-scenario", owner="probe")
		if not done.wait(60):
			report["scenario"] = "timeout"
			return report
		report.update(state)
		shutdown_started = time.perf_counter()
		shutdown = runtime.shutdown(timeout=5.0)
		report["shutdown_ms"] = round((time.perf_counter() - shutdown_started) * 1000, 2)
		report["shutdown_clean"] = shutdown.clean
		report["loop_thread_exited"] = shutdown.loop_thread_exited
		report["survivors"] = len(shutdown.survivors)
		report["blocking_worker_closed"] = worker.stats().closed
		report["blocking_worker_running"] = worker.stats().running
	finally:
		threads_after = sorted(thread.name for thread in threading.enumerate())
		report["threads_after"] = threads_after
		report["probe_threads_left"] = [
			name for name in threads_after if "ChessBeacon" in name and "ProbeLauncher" not in name
		]
		report["ok"] = bool(report.get("shutdown_clean") and report.get("blocking_worker_closed"))
		if not report["ok"]:
			report["traceback"] = traceback.format_exc()
		REPORT_PATH.write_text(json.dumps(report, indent=1), encoding="utf-8")
	return report


async def _noop(index: int) -> int:
	await asyncio.sleep(0)
	return index


if __name__ == "__main__":
	print(json.dumps(run_probe(), indent=1))
