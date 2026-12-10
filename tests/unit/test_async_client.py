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
from globalPlugins.accessibleLichess.accessible_lichess.lichess.game_history import (
	AsyncLichessGameExport,
	AsyncLichessGameHistory,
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


class FakeGameHistoryClient:
	"""Stand-in for the authenticated coroutine client the history API reads through."""

	def __init__(self, *, events=None, payload=None, error=None) -> None:
		self.events = list(events or [])
		self.payload = payload
		self.error = error
		self.stream_calls: list[tuple[str, str]] = []
		self.json_calls: list[str] = []

	async def iter_ndjson(self, path, *, accept="application/x-ndjson", **kwargs):
		self.stream_calls.append((path, accept))
		for event in self.events:
			yield event

	async def get_json(self, path):
		self.json_calls.append(path)
		if self.error is not None:
			raise self.error
		return self.payload


def _ndjson_event(game_id: str, *, last_move_at: int) -> dict:
	return {
		"id": game_id,
		"rated": True,
		"variant": "standard",
		"speed": "blitz",
		"createdAt": last_move_at - 60_000,
		"lastMoveAt": last_move_at,
		"status": "resign",
		"winner": "white",
		"players": {
			"white": {"user": {"name": "Me", "id": "me"}, "rating": 1500},
			"black": {"user": {"name": "Opponent", "id": "opponent"}, "rating": 1520},
		},
	}


def test_async_history_batch_builds_the_incremental_window_query():
	client = FakeGameHistoryClient(events=[_ndjson_event("game0001", last_move_at=5000)])
	history = AsyncLichessGameHistory(client, account_id="me")

	items = run(
		history.iter_user_game_summaries(
			"Me",
			limit=3,
			since_ms=1000,
			until_ms=4000,
			account_id="me",
		)
	)

	assert [item.game_id for item in items] == ["game0001"]
	path, accept = client.stream_calls[0]
	assert accept == "application/x-ndjson"
	assert path.startswith("/api/games/user/Me?")
	assert "max=3" in path and "finished=true" in path and "clocks=true" in path
	assert "since=1000" in path and "until=4000" in path


def test_async_history_batch_stops_consuming_when_the_fence_flips():
	client = FakeGameHistoryClient(
		events=[
			_ndjson_event("game0003", last_move_at=3000),
			_ndjson_event("game0002", last_move_at=2000),
			_ndjson_event("game0001", last_move_at=1000),
		]
	)
	history = AsyncLichessGameHistory(client, account_id="me")
	asked: list[int] = []

	def stop_immediately() -> bool:
		asked.append(len(asked))
		return True

	items = run(
		history.iter_user_game_summaries(
			"Me", limit=10, account_id="me", should_stop=stop_immediately
		)
	)

	# The fence is checked after each row, so the first row is kept and the rest
	# of the stream is abandoned instead of downloaded and discarded.
	assert [item.game_id for item in items] == ["game0003"]
	assert len(asked) == 1


def test_async_history_rejects_an_invalid_batch_request():
	history = AsyncLichessGameHistory(FakeGameHistoryClient(), account_id="me")
	with pytest.raises(ValueError):
		run(history.iter_user_game_summaries("   ", limit=10))
	with pytest.raises(ValueError):
		run(history.iter_user_game_summaries("Me", limit=0))


def test_async_history_fetch_summary_uses_the_json_export_query():
	client = FakeGameHistoryClient(payload=_ndjson_event("game0009", last_move_at=9000))
	history = AsyncLichessGameHistory(client, account_id="me")

	summary = run(history.fetch_game_summary("game0009", account_username="Me", account_id="me"))

	assert summary.game_id == "game0009"
	assert client.json_calls == ["/game/export/game0009?clocks=true&opening=true&moves=false&pgnInJson=false"]


def test_async_history_fetch_summary_rejects_an_invalid_game_id():
	history = AsyncLichessGameHistory(FakeGameHistoryClient(), account_id="me")
	with pytest.raises(ValueError):
		run(history.fetch_game_summary("short"))


class FakePgnClient:
	"""Stand-in for the coroutine client a PGN export is read through."""

	def __init__(self, text: str = "[Event \"T\"]\n[Site \"https://lichess.org/game0001\"]\n\n1. e4 *\n") -> None:
		self.text = text
		self.calls: list[tuple[str, str]] = []

	async def get_text(self, path, *, accept="text/plain"):
		self.calls.append((path, accept))
		return self.text


def test_async_export_reads_the_pgn_export_path():
	client = FakePgnClient()
	export = AsyncLichessGameExport(client, account_id="me")

	text = run(export.fetch_pgn("game0001"))

	assert text.startswith("[Event")
	assert client.calls == [("/game/export/game0001", "application/x-chess-pgn")]


def test_async_export_rejects_an_empty_body_and_a_bad_game_id():
	export = AsyncLichessGameExport(FakePgnClient("   \n"), account_id="me")
	with pytest.raises(ValueError):
		run(export.fetch_pgn("game0001"))

	with pytest.raises(ValueError):
		run(AsyncLichessGameExport(FakePgnClient()).fetch_pgn("short"))


def test_async_export_keeps_a_public_fetch_unauthenticated():
	client = FakePgnClient()
	export = AsyncLichessGameExport(client, account_id=None)

	run(export.fetch_pgn("game0001"))

	# A public export never carries an account partition, so the gateway cannot
	# share its single-flight entry with an authenticated read.
	assert client.calls == [("/game/export/game0001", "application/x-chess-pgn")]


class RecordingAsyncGateway:
	"""Minimal coroutine gateway: records the identity, then runs the work."""

	def __init__(self) -> None:
		self.identities: list[object] = []

	async def execute(self, identity, work, *, priority=None, deduplicable=True):
		self.identities.append((identity, deduplicable))
		return await work()


def test_async_export_identity_describes_the_credential_actually_sent():
	client = FakePgnClient()
	gateway = RecordingAsyncGateway()
	export = AsyncLichessGameExport(client, gateway=gateway, account_id="me", credentialed=True)

	run(export.fetch_pgn("game0001"))
	identity, deduplicable = gateway.identities[0]
	assert identity.auth_partition == "authenticated"
	assert identity.account_partition == "me"
	assert deduplicable is True

	# The same account with no live credential is a public request: its identity
	# must not be shared with an authenticated single-flight entry.
	gateway.identities.clear()
	public = AsyncLichessGameExport(client, gateway=gateway, account_id="me", credentialed=False)
	run(public.fetch_pgn("game0001"))
	identity, _deduplicable = gateway.identities[0]
	assert identity.auth_partition == "public"
	assert identity.account_partition == "me"
