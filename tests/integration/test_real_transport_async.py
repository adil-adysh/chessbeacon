"""Integration tests using the real HTTPX AsyncLichessTransport against a loopback HTTP server."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	RequestPriority,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_gateway import AsyncLichessApiGateway
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_transport import AsyncLichessTransport
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessRateLimitError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.gateway import RequestIdentity
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming.rate_limit import (
	RateLimitAuthority,
)


class _LoopbackServer:
	"""Real TCP loopback server supporting JSON, PGN, HTTP 429, and silent streams."""

	def __init__(self) -> None:
		self.release_silent_stream = threading.Event()
		self.requests_seen: list[str] = []
		server_ref = self

		class Handler(BaseHTTPRequestHandler):
			protocol_version = "HTTP/1.1"

			def log_message(self, format: str, *args) -> None:
				return

			def do_GET(self) -> None:
				server_ref.requests_seen.append(self.path)
				if self.path == "/api/test/json":
					body = json.dumps({"ok": True, "path": self.path}).encode("utf-8")
					self.send_response(200)
					self.send_header("Content-Type", "application/json")
					self.send_header("Content-Length", str(len(body)))
					self.end_headers()
					self.wfile.write(body)
				elif self.path == "/api/test/429":
					self.send_response(429)
					self.send_header("Retry-After", "60")
					self.send_header("Content-Length", "0")
					self.end_headers()
				elif self.path == "/api/test/ndjson":
					lines = b'{"n":1}\n\n{"n":2}\n'
					self.send_response(200)
					self.send_header("Content-Type", "application/x-ndjson")
					self.send_header("Content-Length", str(len(lines)))
					self.end_headers()
					self.wfile.write(lines)
				elif self.path == "/api/test/silent-stream":
					self.send_response(200)
					self.send_header("Content-Type", "application/x-ndjson")
					self.end_headers()
					try:
						self.wfile.write(b'{"hello":true}\n')
						self.wfile.flush()
						server_ref.release_silent_stream.wait(timeout=15.0)
					except OSError:
						pass
				else:
					self.send_response(404)
					self.send_header("Content-Length", "0")
					self.end_headers()

		self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
		self.base_url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
		self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

	def start(self) -> None:
		self._thread.start()

	def stop(self) -> None:
		self.release_silent_stream.set()
		self._httpd.shutdown()
		self._httpd.server_close()
		self._thread.join(timeout=2.0)


def test_real_httpx_finite_ndjson_silent_stream_cancel_and_429_cooldown() -> None:
	srv = _LoopbackServer()
	srv.start()
	now = [100.0]
	authority = RateLimitAuthority(clock=lambda: now[0])
	runtime = ApplicationRuntime(name="RealTransportRuntime")
	runtime.start(wait=True)
	transport = AsyncLichessTransport(base_url=srv.base_url, connect_timeout=2.0, read_timeout=10.0)
	runtime.add_shutdown_hook("http", transport.aclose)
	gw = AsyncLichessApiGateway(runtime, clock=lambda: now[0], rate_limit_authority=authority)
	gw.start()
	runtime.add_shutdown_hook("gw", gw.aclose)
	box: list[dict[str, object]] = []
	err: list[BaseException] = []

	async def _get(path: str) -> dict[str, object]:
		resp = await transport.request("GET", path, headers={"Accept": "application/json"})
		if resp.status_code == 429:
			raise LichessRateLimitError(resp.headers.get("retry-after"))
		return resp.json()

	async def scenario() -> None:
		try:
			# 1. Real finite JSON GET through AsyncLichessApiGateway
			resp = await gw.execute(
				RequestIdentity(method="GET", endpoint="/api/test/json"),
				lambda: _get("/api/test/json"),
				priority=RequestPriority.FOREGROUND,
			)
			assert resp == {"ok": True, "path": "/api/test/json"}

			# 2. Real NDJSON streaming over TCP loopback
			lines: list[str] = []
			async for line in transport.stream_lines("GET", "/api/test/ndjson", read_timeout=5.0):
				if line:
					lines.append(line)
			assert lines == ['{"n":1}', '{"n":2}']

			# 3. Silent stream cancelled mid-read returns quickly without waiting 10s read timeout
			got_first = asyncio.Event()
			stream_lines: list[str] = []

			async def read_silent() -> None:
				async for line in transport.stream_lines("GET", "/api/test/silent-stream", read_timeout=10.0):
					if line:
						stream_lines.append(line)
						got_first.set()

			t_stream = asyncio.create_task(read_silent())
			await asyncio.wait_for(got_first.wait(), timeout=2.0)
			t0 = time.monotonic()
			t_stream.cancel()
			with pytest.raises(asyncio.CancelledError):
				await t_stream
			cancel_elapsed = time.monotonic() - t0
			assert cancel_elapsed < 1.0, f"silent stream cancellation took too long: {cancel_elapsed:.3f}s"

			# 4. Real HTTP 429 blocks subsequent dispatch on the gateway until cooldown clears
			with pytest.raises(LichessRateLimitError):
				await gw.execute(
					RequestIdentity(method="GET", endpoint="/api/test/429"),
					lambda: _get("/api/test/429"),
					priority=RequestPriority.FOREGROUND,
				)
			with pytest.raises(LichessRateLimitError):
				await gw.execute(
					RequestIdentity(method="GET", endpoint="/api/test/json-after-429"),
					lambda: _get("/api/test/json"),
					priority=RequestPriority.WARMUP,
					deduplicable=False,
				)
			assert srv.requests_seen.count("/api/test/json") == 1
			box.append({"cancel_elapsed": cancel_elapsed, "stream_lines": stream_lines})
		except BaseException as exc:  # noqa: BLE001
			err.append(exc)

	done = threading.Event()

	async def _wrapped_scenario() -> None:
		try:
			await scenario()
		finally:
			done.set()

	try:
		runtime.submit(_wrapped_scenario, name="real-transport", owner="test")
		assert done.wait(timeout=8.0)
		if err:
			raise err[0]
		assert box[0]["stream_lines"] == ['{"hello":true}']
	finally:
		report = runtime.shutdown(timeout=2.0)
		srv.stop()
		assert report.clean is True, report.summary()
