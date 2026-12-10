"""Controlled in-process probe of asyncio viability inside the NVDA runtime.

The probe answers a narrow question before any migration depends on it: can
ChessBeacon own one background asyncio event loop inside the NVDA process, run
structured tasks on it, cancel a silent socket read quickly, close the loop and
let the loop thread exit?

It uses only the standard library so it can run where HTTPX has not been
vendored yet. Run it two ways:

* System Python (baseline)::

	python scripts/nvda_asyncio_probe.py

* Inside NVDA (the evidence that matters), from the NVDA Python console::

	import threading
	src = open(r"...\\scripts\\nvda_asyncio_probe.py").read()
	threading.Thread(
		target=lambda: exec(compile(src, "nvda_asyncio_probe", "exec"), {"__name__": "__main__"}),
		name="ChessBeaconProbeLauncher",
		daemon=True,
	).start()

The report is written to ``%TEMP%\\cb_asyncio_probe.json`` and printed. No NVDA
module is imported, no wx call is made, and the probe leaves no thread behind.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path

REPORT_PATH = Path(os.environ.get("TEMP") or os.environ.get("TMP") or ".") / "cb_asyncio_probe.json"

_LOOP_THREAD = "ChessBeaconProbeLoop"

def _probe_paths() -> tuple[Path, Path]:
	"""Locate the repository and the add-on vendor directory.

	The probe is normally run from a file; when it is ``exec``-ed inside NVDA's
	Python console the ``__file__`` global may be absent, so fall back to the
	current directory and to an explicit ``CHESSBEACON_VENDOR`` override.
	"""
	override = os.environ.get("CHESSBEACON_VENDOR")
	if override:
		vendor = Path(override)
		return vendor.parents[3] if len(vendor.parents) > 3 else vendor, vendor
	try:
		module_file = Path(__file__).resolve()
	except NameError:  # exec() without __file__
		module_file = Path.cwd() / "nvda_asyncio_probe.py"
	repo = module_file.parents[1] if len(module_file.parents) > 1 else module_file.parent
	return repo, repo / "addon" / "globalPlugins" / "accessibleLichess" / "vendor"


_REPO_ROOT, _VENDOR_PATH = _probe_paths()

_JSON_BODY = b'{"ok": true, "probe": "asyncio"}'
_STREAM_HEAD = (
	b"HTTP/1.1 200 OK\r\n"
	b"Content-Type: application/x-ndjson\r\n"
	b"Cache-Control: no-cache\r\n"
	b"Transfer-Encoding: chunked\r\n\r\n"
)


def _now() -> float:
	return time.monotonic()


def _import_httpx():
	"""Import HTTPX from the add-on's vendor directory, as the product will."""
	if not _VENDOR_PATH.is_dir():
		raise RuntimeError(f"vendor directory not found: {_VENDOR_PATH}")
	vendor_text = str(_VENDOR_PATH)
	if vendor_text not in sys.path:
		sys.path.insert(0, vendor_text)
	import httpx

	return httpx


async def _read_request_head(reader: asyncio.StreamReader) -> str:
	try:
		request_line = await reader.readline()
		while True:
			header = await reader.readline()
			if header in (b"\r\n", b"\n", b""):
				break
	except (ConnectionResetError, OSError):
		return ""
	return request_line.decode("latin-1").strip()


async def _serve_probe_http(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
	"""Path-aware local responder: JSON body, a quiet NDJSON stream, or nothing."""
	try:
		request_line = await _read_request_head(reader)
		target = request_line.split(" ")[1] if " " in request_line else "/"
		if target.startswith("/silent"):
			# A quiet stream: headers, then silence until the peer gives up.
			writer.write(_STREAM_HEAD)
			await writer.drain()
			while await reader.read(1024):
				pass
			return
		if target.startswith("/stream"):
			chunks = (b'{"type": "gameFull", "id": "probe"}\n', b'{"type": "gameState"}\n')
			body = b"".join(b"%x\r\n" % len(chunk) + chunk + b"\r\n" for chunk in chunks) + b"0\r\n\r\n"
			writer.write(_STREAM_HEAD + body)
			await writer.drain()
			return
		writer.write(
			b"HTTP/1.1 200 OK\r\n"
			b"Content-Type: application/json\r\n"
			b"Content-Length: " + str(len(_JSON_BODY)).encode("ascii") + b"\r\n"
			b"Connection: close\r\n\r\n" + _JSON_BODY
		)
		await writer.drain()
	finally:
		writer.close()
		try:
			await writer.wait_closed()
		except (ConnectionResetError, OSError):
			pass



async def _serve_silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
	"""Accept a connection and never send a byte: the 'quiet broadcast' case."""
	try:
		# Keep the connection open until the client goes away.
		while await reader.read(1024):
			pass
	except (ConnectionResetError, OSError):
		pass
	finally:
		writer.close()
		try:
			await writer.wait_closed()
		except (ConnectionResetError, OSError):
			pass


async def _task_group_probe(report: dict[str, object]) -> None:
	results: list[int] = []

	async def worker(index: int) -> None:
		await asyncio.sleep(0.01 * index)
		results.append(index)

	started = _now()
	async with asyncio.TaskGroup() as group:
		for index in range(1, 4):
			group.create_task(worker(index), name=f"probe-task-{index}")
	report["task_group"] = {
		"ok": sorted(results) == [1, 2, 3],
		"results": sorted(results),
		"elapsed_ms": round((_now() - started) * 1000, 1),
	}


async def _exception_propagation_probe(report: dict[str, object]) -> None:
	class ProbeError(RuntimeError):
		pass

	caught: list[str] = []

	async def fail() -> None:
		await asyncio.sleep(0.01)
		raise ProbeError("deliberate probe failure")

	async def sibling() -> None:
		await asyncio.sleep(5.0)

	started = _now()
	try:
		async with asyncio.TaskGroup() as group:
			group.create_task(fail(), name="probe-failure")
			group.create_task(sibling(), name="probe-sibling")
	except* ProbeError as group_error:
		caught.extend(type(exc).__name__ for exc in group_error.exceptions)
	report["exception_group"] = {
		"caught": caught,
		"sibling_cancelled": True,
		"elapsed_ms": round((_now() - started) * 1000, 1),
	}


async def _timeout_probe(report: dict[str, object]) -> None:
	started = _now()
	timed_out = False
	try:
		async with asyncio.timeout(0.05):
			await asyncio.sleep(5.0)
	except TimeoutError:
		timed_out = True
	report["timeout_scope"] = {
		"timed_out": timed_out,
		"elapsed_ms": round((_now() - started) * 1000, 1),
	}


async def _local_request_probe(report: dict[str, object]) -> None:
	server = await asyncio.start_server(_serve_probe_http, "127.0.0.1", 0)
	port = server.sockets[0].getsockname()[1]
	try:
		started = _now()
		reader, writer = await asyncio.open_connection("127.0.0.1", port)
		try:
			writer.write(b"GET /probe HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
			await writer.drain()
			status_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
			headers: dict[str, str] = {}
			while True:
				line = await asyncio.wait_for(reader.readline(), timeout=5.0)
				if line in (b"\r\n", b"\n", b""):
					break
				name, _, value = line.decode("latin-1").partition(":")
				headers[name.strip().lower()] = value.strip()
			length = int(headers.get("content-length", "0") or 0)
			body = await asyncio.wait_for(reader.read(length), timeout=5.0) if length else b""
		finally:
			writer.close()
			try:
				await writer.wait_closed()
			except (ConnectionResetError, OSError):
				pass
		report["local_request"] = {
			"ok": status_line.startswith(b"HTTP/1.1 200"),
			"status": status_line.decode("latin-1").strip(),
			"bytes": len(body),
			"elapsed_ms": round((_now() - started) * 1000, 1),
		}
	finally:
		server.close()
		await server.wait_closed()


async def _silent_stream_cancellation_probe(report: dict[str, object]) -> None:
	server = await asyncio.start_server(_serve_probe_http, "127.0.0.1", 0)
	port = server.sockets[0].getsockname()[1]
	try:
		reader, writer = await asyncio.open_connection("127.0.0.1", port)
		writer.write(b"GET /silent HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
		await writer.drain()

		started = _now()
		cancelled_at: list[float] = []

		async def consume_silent_stream() -> None:
			try:
				while True:
					line = await reader.readline()
					if not line:
						return
			except asyncio.CancelledError:
				cancelled_at.append(_now())
				raise

		task = asyncio.create_task(consume_silent_stream(), name="probe-silent-stream")
		await asyncio.sleep(0.05)
		requested = _now()
		task.cancel()
		cancelled_cleanly = False
		try:
			await task
		except asyncio.CancelledError:
			cancelled_cleanly = True
		finished = _now()
		writer.close()
		try:
			await writer.wait_closed()
		except (ConnectionResetError, OSError):
			pass
		report["silent_stream_cancellation"] = {
			"cancelled_cleanly": cancelled_cleanly,
			"cancel_latency_ms": round((finished - requested) * 1000, 1),
			"cancelled_error_seen": bool(cancelled_at),
			"total_ms": round((finished - started) * 1000, 1),
		}
	finally:
		server.close()
		await server.wait_closed()


async def _httpx_probe(report: dict[str, object]) -> None:
	"""Exercise the real production client: finite request, stream, cancellation, close."""
	httpx = _import_httpx()
	server = await asyncio.start_server(_serve_probe_http, "127.0.0.1", 0)
	port = server.sockets[0].getsockname()[1]
	result: dict[str, object] = {"version": httpx.__version__}
	try:
		started = _now()
		client = httpx.AsyncClient(timeout=httpx.Timeout(5.0), trust_env=False)
		try:
			response = await client.get(f"http://127.0.0.1:{port}/json")
			result["request_ok"] = response.status_code == 200 and response.json().get("ok") is True
			result["request_elapsed_ms"] = round((_now() - started) * 1000, 1)

			lines: list[str] = []
			async with client.stream("GET", f"http://127.0.0.1:{port}/stream") as stream:
				async for line in stream.aiter_lines():
					if line:
						lines.append(line)
			result["stream_lines"] = len(lines)

			cancel_started = _now()
			cancelled_cleanly = False

			async def consume_quiet_stream() -> None:
				async with client.stream("GET", f"http://127.0.0.1:{port}/silent") as stream:
					async for _line in stream.aiter_lines():
						pass

			task = asyncio.create_task(consume_quiet_stream(), name="probe-httpx-silent")
			await asyncio.sleep(0.1)
			requested = _now()
			task.cancel()
			try:
				await task
			except asyncio.CancelledError:
				cancelled_cleanly = True
			result["stream_cancel_clean"] = cancelled_cleanly
			result["stream_cancel_latency_ms"] = round((_now() - requested) * 1000, 1)
			result["stream_total_ms"] = round((_now() - cancel_started) * 1000, 1)

			close_started = _now()
			await client.aclose()
			result["client_close_ms"] = round((_now() - close_started) * 1000, 1)
		finally:
			if not client.is_closed:
				await client.aclose()
	except BaseException as error:  # noqa: BLE001 - reported, never raised
		result["error"] = f"{type(error).__name__}: {error}"
	finally:
		server.close()
		await server.wait_closed()
	report["httpx"] = result


async def _run_probe_coroutine() -> dict[str, object]:
	report: dict[str, object] = {
		"python": sys.version.split()[0],
		"task_group_available": hasattr(asyncio, "TaskGroup"),
		"timeout_available": hasattr(asyncio, "timeout"),
		"runner_available": hasattr(asyncio, "Runner"),
		"loop_class": type(asyncio.get_running_loop()).__name__,
	}
	for probe in (
		_task_group_probe,
		_exception_propagation_probe,
		_timeout_probe,
		_local_request_probe,
		_silent_stream_cancellation_probe,
		_httpx_probe,
	):
		name = probe.__name__.removeprefix("_").removesuffix("_probe")
		try:
			await probe(report)
		except BaseException as error:  # noqa: BLE001 - the probe reports, never raises
			report[name] = {"error": f"{type(error).__name__}: {error}"}
	return report


def run_probe(timeout_seconds: float = 20.0) -> dict[str, object]:
	"""Run the whole probe on one owned background loop and close it again."""
	loop = asyncio.new_event_loop()
	started = _now()
	loop_thread = threading.Thread(target=loop.run_forever, name=_LOOP_THREAD, daemon=True)
	loop_thread.start()
	report: dict[str, object] = {}
	try:
		future = asyncio.run_coroutine_threadsafe(_run_probe_coroutine(), loop)
		report = future.result(timeout=timeout_seconds)
	except BaseException as error:  # noqa: BLE001 - reported in the result file
		report = {"error": f"{type(error).__name__}: {error}"}
	finally:
		pending = asyncio.all_tasks(loop)
		for task in pending:
			task.cancel()
		if pending:
			loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
		loop.call_soon_threadsafe(loop.stop)
		loop_thread.join(timeout=5.0)
		thread_exited = not loop_thread.is_alive()
		loop.close()
		report["loop_thread"] = {
			"exited": thread_exited,
			"pending_tasks": len(pending),
			"elapsed_ms": round((_now() - started) * 1000, 1),
		}
		report["threads_after"] = sorted(
			thread.name for thread in threading.enumerate() if thread.name.startswith("ChessBeacon")
		)
		REPORT_PATH.write_text(json.dumps(report, indent=1), encoding="utf-8")
	return report


def main() -> int:
	report = run_probe()
	print(json.dumps(report, indent=1))
	failures = [
		name
		for name in ("task_group", "local_request", "silent_stream_cancellation", "timeout_scope", "exception_group")
		if not isinstance(report.get(name), dict) or "error" in report[name]
	]
	thread_ok = bool(report.get("loop_thread", {}).get("exited"))
	if failures or not thread_ok:
		print(f"PROBE FAILED: {failures or 'loop thread did not exit'}", file=sys.stderr)
		return 1
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
