"""Tests for the asynchronous Lichess clients (coroutine layer above the transport)."""

from __future__ import annotations

import asyncio
import json

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_client import (
	AsyncAuthenticatedLichessClient,
	AsyncLichessClient,
	parse_ndjson_line,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_transport import (
	AsyncHttpResponse,
	HttpTransportRejected,
	HttpTransportTimeout,
	HttpTransportUnavailable,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import (
	LichessConnectionError,
	LichessHTTPError,
	LichessRateLimitError,
	LichessTimeoutError,
)


class FakeTransport:
	"""Deterministic stand-in for :class:`AsyncLichessTransport`."""

	def __init__(self, *, response=None, lines=None, error=None, stream_errors=None):
		self.response = response or AsyncHttpResponse(200, {}, b"{}")
		self.lines = list(lines or [])
		self.error = error
		self.stream_errors = list(stream_errors or [])
		self.calls: list[dict[str, object]] = []
		self.stream_calls: list[dict[str, object]] = []

	async def request(self, method, path, *, token=None, headers=None, content=None, read_timeout=None):
		self.calls.append(
			{
				"method": method,
				"path": path,
				"token": token,
				"headers": dict(headers or {}),
				"content": content,
			}
		)
		if self.error is not None:
			raise self.error
		return self.response

	async def stream_lines(self, method, path, *, token=None, headers=None, content=None, read_timeout=None):
		self.stream_calls.append({"method": method, "path": path, "token": token, "headers": dict(headers or {})})
		if self.stream_errors:
			raise self.stream_errors.pop(0)
		for line in self.lines:
			yield line


def run(coroutine):
	return asyncio.run(coroutine)


def test_public_get_user_parses_identity():
	response = AsyncHttpResponse(200, {}, json.dumps({"id": "abc", "username": "Alice", "title": "WGM"}).encode())
	transport = FakeTransport(response=response)
	user = run(AsyncLichessClient(transport).get_user("Alice"))
	assert user.id == "abc"
	assert user.username == "Alice"
	assert user.title == "WGM"
	assert transport.calls[0]["path"] == "/api/user/Alice"
	assert transport.calls[0]["token"] is None


def test_public_get_user_rejects_empty_username():
	with pytest.raises(ValueError):
		run(AsyncLichessClient(FakeTransport()).get_user("   "))


def test_authenticated_requests_carry_the_token_and_content_type():
	transport = FakeTransport(response=AsyncHttpResponse(200, {}, b'{"ok": true}'))
	client = AsyncAuthenticatedLichessClient(transport, "secret")
	run(client.post_form("/api/challenge/open", {"clock.limit": "300"}))

	call = transport.calls[0]
	assert call["token"] == "secret"
	assert call["method"] == "POST"
	assert call["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
	assert call["content"] == b"clock.limit=300"


def test_authenticated_delete_returns_none():
	transport = FakeTransport(response=AsyncHttpResponse(204, {}, b""))
	assert run(AsyncAuthenticatedLichessClient(transport, "t").delete("/api/account/email")) is None


def test_rate_limit_carries_retry_after():
	transport = FakeTransport(response=AsyncHttpResponse(429, {"Retry-After": "42"}, b""))
	with pytest.raises(LichessRateLimitError) as info:
		run(AsyncAuthenticatedLichessClient(transport, "t").get_json("/api/account"))
	assert info.value.retry_after == "42"


def test_http_errors_carry_the_status_code():
	transport = FakeTransport(response=AsyncHttpResponse(404, {}, b""))
	with pytest.raises(LichessHTTPError) as info:
		run(AsyncLichessClient(transport).get_text("/api/user/missing"))
	assert info.value.status_code == 404


def test_transport_failures_map_to_the_existing_vocabulary():
	timeout_transport = FakeTransport(error=HttpTransportTimeout("slow"))
	with pytest.raises(LichessTimeoutError):
		run(AsyncLichessClient(timeout_transport).get_user("alice"))

	unavailable_transport = FakeTransport(error=HttpTransportUnavailable("refused"))
	with pytest.raises(LichessConnectionError):
		run(AsyncAuthenticatedLichessClient(unavailable_transport, "t").get_json("/api/account"))


def test_ndjson_skips_blank_lines_and_parses_events():
	transport = FakeTransport(lines=["", '{"type": "gameFull"}', "   ", '{"type": "gameState"}'])

	async def collect():
		return [event async for event in AsyncLichessClient(transport).iter_ndjson("/api/stream/event")]

	events = run(collect())
	assert events == [{"type": "gameFull"}, {"type": "gameState"}]


def test_ndjson_rejects_malformed_payloads():
	assert parse_ndjson_line("") is None
	assert parse_ndjson_line('{"a": 1}') == {"a": 1}
	with pytest.raises(ValueError):
		parse_ndjson_line("{not json}")
	with pytest.raises(ValueError):
		parse_ndjson_line("[1, 2]")


def test_ndjson_reconnects_after_a_transport_failure():
	transport = FakeTransport(
		lines=['{"type": "gameState"}'],
		stream_errors=[HttpTransportUnavailable("reset")],
	)

	async def collect():
		client = AsyncLichessClient(transport)
		return [event async for event in client.iter_ndjson("/api/stream/game/x", max_reconnects=1, reconnect_delay=0)]

	events = run(collect())
	assert events == [{"type": "gameState"}]
	assert len(transport.stream_calls) == 2


def test_ndjson_gives_up_after_the_configured_reconnects():
	transport = FakeTransport(stream_errors=[HttpTransportUnavailable("reset"), HttpTransportUnavailable("reset")])

	async def collect():
		client = AsyncLichessClient(transport)
		return [e async for e in client.iter_ndjson("/api/stream/game/x", max_reconnects=1, reconnect_delay=0)]

	with pytest.raises(LichessTimeoutError):
		run(collect())


def test_cancelling_an_ndjson_consumer_cancels_the_stream():
	class BlockingTransport(FakeTransport):
		def __init__(self):
			super().__init__()
			self.closed = False

		async def stream_lines(self, method, path, *, token=None, headers=None, content=None, read_timeout=None):
			try:
				await asyncio.Event().wait()
				yield "{}"
			finally:
				self.closed = True

	async def scenario():
		transport = BlockingTransport()
		client = AsyncLichessClient(transport)
		received: list[dict] = []

		async def consume() -> None:
			async for event in client.iter_ndjson("/api/stream/game/x"):
				received.append(event)

		task = asyncio.create_task(consume(), name="client-stream")
		await asyncio.sleep(0.05)
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task
		return received, transport

	received, transport = run(scenario())
	assert received == []
	assert transport.closed is True, "the stream's cleanup must run when the consumer is cancelled"


def test_stream_rejection_is_terminal_and_not_retried():
    transport = FakeTransport(stream_errors=[HttpTransportRejected(404)])

    async def collect():
        client = AsyncLichessClient(transport)
        return [event async for event in client.iter_ndjson("/api/stream/game/x", max_reconnects=3, reconnect_delay=0)]

    with pytest.raises(LichessHTTPError) as info:
        run(collect())
    assert info.value.status_code == 404
    assert len(transport.stream_calls) == 1, "a 404 stream must not be retried"
