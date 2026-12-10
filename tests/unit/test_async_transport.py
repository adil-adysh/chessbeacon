"""Transport-level tests against a real loopback HTTP server.

These tests use the production asynchronous transport (HTTPX on asyncio), not a
mock: the point is to prove what actually happens when a quiet Lichess stream is
cancelled, and that a response is closed by the coroutine that owns it.

The add-on's vendor directory is put on ``sys.path`` by ``tests/conftest.py`` (it
mirrors the add-on's own import path), so ``import httpx`` here resolves to the
pinned vendored copy.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_transport import (
	AsyncLichessTransport,
	HttpTransportTimeout,
)

NDJSON_LINES = [json.dumps({"type": "gameFull", "id": "abc"}), json.dumps({"type": "gameState"})]


class _Handler(BaseHTTPRequestHandler):
	protocol_version = "HTTP/1.1"

	#: Paths whose ``Authorization`` header was observed.
	sees_authorization: ClassVar[dict[str, str | None]] = {}
	#: Number of silent streams currently open (closed when the client goes away).
	silent_open = 0

	def log_message(self, *_args) -> None:  # keep test output readable
		return

	def do_GET(self) -> None:
		type(self).sees_authorization[self.path] = self.headers.get("Authorization")
		if self.path == "/json":
			body = json.dumps({"ok": True}).encode()
			self.send_response(200)
			self.send_header("Content-Type", "application/json")
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body)
			return
		if self.path == "/missing":
			self.send_response(404)
			self.send_header("Content-Length", "0")
			self.end_headers()
			return
		if self.path == "/ndjson":
			self.send_response(200)
			self.send_header("Content-Type", "application/x-ndjson")
			self.send_header("Transfer-Encoding", "chunked")
			self.end_headers()
			for line in NDJSON_LINES:
				payload = (line + "\n").encode()
				self.wfile.write(b"%x\r\n" % len(payload) + payload + b"\r\n")
				self.wfile.flush()
				time.sleep(0.01)
			self.wfile.write(b"0\r\n\r\n")
			self.wfile.flush()
			return
		if self.path == "/silent":
			# Headers promise a body that never arrives: a quiet stream.
			self.send_response(200)
			self.send_header("Content-Type", "application/x-ndjson")
			self.send_header("Content-Length", "1048576")
			self.end_headers()
			type(self).silent_open += 1
			try:
				while True:
					time.sleep(0.02)
					if self.wfile.closed:
						return
			except (ConnectionResetError, OSError):
				return
			finally:
				type(self).silent_open -= 1
		self.send_response(404)
		self.send_header("Content-Length", "0")
		self.end_headers()


@pytest.fixture
def server():
	_Handler.sees_authorization = {}
	_Handler.silent_open = 0
	httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
	httpd.daemon_threads = True
	thread = threading.Thread(target=httpd.serve_forever, name="TransportTestServer", daemon=True)
	thread.start()
	host, port = httpd.server_address[:2]
	try:
		yield f"http://{host}:{port}"
	finally:
		httpd.shutdown()
		httpd.server_close()
		thread.join(timeout=5.0)


def _run(coroutine):
	return asyncio.run(coroutine)


def test_finite_request_returns_status_headers_and_body(server):
	async def scenario():
		transport = AsyncLichessTransport(base_url=server)
		try:
			response = await transport.request("GET", "/json")
			assert response.status_code == 200
			assert response.json() == {"ok": True}
			assert "application/json" in response.headers.get("content-type", "")
			missing = await transport.request("GET", "/missing")
			assert missing.status_code == 404
			assert missing.body == b""
		finally:
			await transport.aclose()

	_run(scenario())


def test_credentials_never_leak_into_public_requests(server):
	async def scenario():
		transport = AsyncLichessTransport(base_url=server)
		try:
			await transport.request("GET", "/json", token="secret-token")
			await transport.request("GET", "/other")
		finally:
			await transport.aclose()

	_run(scenario())
	assert _Handler.sees_authorization["/json"] == "Bearer secret-token"
	assert _Handler.sees_authorization["/other"] is None


def test_ndjson_stream_yields_decoded_lines(server):
	async def scenario():
		transport = AsyncLichessTransport(base_url=server)
		lines: list[str] = []
		try:
			async for line in transport.stream_lines("GET", "/ndjson"):
				if line:
					lines.append(line)
		finally:
			await transport.aclose()
		return lines

	lines = _run(scenario())
	assert lines == NDJSON_LINES


def test_cancelling_a_silent_stream_is_immediate(server):
	async def scenario():
		transport = AsyncLichessTransport(base_url=server, read_timeout=300.0)
		received: list[str] = []

		async def consume() -> None:
			async for line in transport.stream_lines("GET", "/silent"):
				received.append(line)

		try:
			task = asyncio.create_task(consume(), name="silent-stream")
			await asyncio.sleep(0.2)
			started = time.monotonic()
			task.cancel()
			with pytest.raises(asyncio.CancelledError):
				await task
			latency = time.monotonic() - started
		finally:
			await transport.aclose()
		return latency, received

	latency, received = _run(scenario())
	assert received == []
	assert latency < 0.5, f"cancelling a silent stream took {latency * 1000:.0f} ms"


def test_read_timeout_does_not_hang_a_silent_stream(server):
	async def scenario():
		transport = AsyncLichessTransport(base_url=server, read_timeout=60.0)
		try:
			async def consume() -> None:
				async for _line in transport.stream_lines("GET", "/silent", read_timeout=0.2):
					pass

			started = time.monotonic()
			with pytest.raises(HttpTransportTimeout):
				await consume()
			return time.monotonic() - started
		finally:
			await transport.aclose()

	elapsed = _run(scenario())
	assert elapsed < 3.0, f"a 0.2 s read timeout took {elapsed:.2f}s"


def test_closing_the_transport_closes_every_client(server):
	async def scenario():
		transport = AsyncLichessTransport(base_url=server)
		await transport.request("GET", "/json")
		await transport.request("GET", "/json", token="token-a")
		await transport.request("GET", "/json", token="token-b")
		assert transport.open_clients == 3
		await transport.retire_token("token-a")
		assert transport.open_clients == 2
		await transport.aclose()
		assert transport.open_clients == 0
		await transport.aclose()  # idempotent

	_run(scenario())


def test_transport_rejects_use_after_close(server):
	async def scenario():
		transport = AsyncLichessTransport(base_url=server)
		await transport.aclose()
		with pytest.raises(OSError):
			await transport.request("GET", "/json")

	_run(scenario())
