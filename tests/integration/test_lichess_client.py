import threading
from email.message import Message
from urllib.error import HTTPError

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import (
	AuthenticatedLichessClient,
	LichessClient,
	LichessConnectionError,
	LichessHTTPError,
	LichessRateLimitError,
	LichessTimeoutError,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import (
	HTTPResponse,
	urllib_transport,
)


class FakeTransport:
	def __init__(self, response: HTTPResponse | Exception):
		self.response = response
		self.calls: list[tuple[str, float, dict[str, str]]] = []

	def __call__(self, url: str, timeout: float, headers: dict[str, str]) -> HTTPResponse:
		self.calls.append((url, timeout, headers))
		if isinstance(self.response, Exception):
			raise self.response
		return self.response


def response(status: int, body: bytes, headers: dict[str, str] | None = None) -> HTTPResponse:
	return HTTPResponse(status_code=status, headers=headers or {}, body=body)


def test_public_user_lookup_parses_and_validates_response() -> None:
	transport = FakeTransport(response(200, b'{"id":"hikaru","username":"Hikaru","title":"GM"}'))
	client = LichessClient(transport=transport, timeout=3.0)
	user = client.get_user("Hikaru")
	assert (user.id, user.username, user.title) == ("hikaru", "Hikaru", "GM")
	url, timeout, headers = transport.calls[0]
	assert url == "https://lichess.org/api/user/Hikaru"
	assert timeout == 3.0
	assert headers["User-Agent"]


def test_public_user_lookup_surfaces_http_errors() -> None:
	with pytest.raises(LichessHTTPError) as exc:
		LichessClient(transport=FakeTransport(response(404, b"{}"))).get_user("missing")
	assert exc.value.status_code == 404


def test_public_user_lookup_preserves_rate_limit_retry_after() -> None:
	transport = FakeTransport(response(429, b"{}", {"Retry-After": "60"}))
	with pytest.raises(LichessRateLimitError) as exc:
		LichessClient(transport=transport).get_user("player")
	assert exc.value.retry_after == "60"
	assert len(transport.calls) == 1


def test_public_user_lookup_maps_timeout_and_rejects_invalid_json() -> None:
	with pytest.raises(LichessTimeoutError):
		LichessClient(transport=FakeTransport(TimeoutError())).get_user("player")
	with pytest.raises(LichessConnectionError):
		LichessClient(transport=FakeTransport(OSError("connection refused"))).get_user("player")
	with pytest.raises(ValueError, match="JSON"):
		LichessClient(transport=FakeTransport(response(200, b"no json"))).get_user("player")
	with pytest.raises(ValueError, match="id or username"):
		LichessClient(transport=FakeTransport(response(200, b'{"id":7,"username":"player"}'))).get_user("player")


def test_ndjson_stream_yields_objects_and_closes_on_cancellation() -> None:
	cancel = threading.Event()
	transport = FakeTransport(response(200, b'{"type":"one"}\n{"type":"two"}\n'))
	client = LichessClient(transport=transport)
	stream = client.iter_ndjson("/api/stream/event", cancel_event=cancel)
	assert next(stream) == {"type": "one"}
	cancel.set()
	assert list(stream) == []


def test_ndjson_stream_reconnects_only_up_to_the_requested_limit() -> None:
	responses: list[HTTPResponse | Exception] = [TimeoutError("disconnect"), response(200, b'{"type":"resumed"}\n')]

	def transport(url: str, timeout: float, headers: dict[str, str]) -> HTTPResponse:
		item = responses.pop(0)
		if isinstance(item, Exception):
			raise item
		return item

	events = list(LichessClient(transport=transport).iter_ndjson(
		"/api/stream/event", threading.Event(), max_reconnects=1, reconnect_delay=0,
	))
	assert events == [{"type": "resumed"}]


def test_closing_ndjson_iterator_closes_the_underlying_stream() -> None:
	class FakeStream:
		closed = False

		def __iter__(self):
			yield b'{"type":"one"}\n'
			yield b'{"type":"two"}\n'

		def close(self):
			self.closed = True

	stream = FakeStream()
	iterator = LichessClient(transport=lambda *args: HTTPResponse(200, {}, stream=stream)).iter_ndjson(
		"/api/stream/event", threading.Event(),
	)
	assert next(iterator) == {"type": "one"}
	iterator.close()
	assert stream.closed is True


def test_cancellation_after_yield_does_not_read_another_stream_line() -> None:
	class CountingStream:
		reads = 0

		def __iter__(self):
			self.reads += 1
			yield b'{"type":"one"}\n'
			self.reads += 1
			raise TimeoutError("would block waiting for another event")

		def close(self):
			pass

	underlying = CountingStream()
	cancel = threading.Event()
	iterator = LichessClient(transport=lambda *args: HTTPResponse(200, {}, stream=underlying)).iter_ndjson(
		"/api/stream/event", cancel,
	)
	assert next(iterator) == {"type": "one"}
	cancel.set()
	assert list(iterator) == []
	assert underlying.reads == 1


def test_timeout_while_reading_public_user_body_is_mapped_to_client_error() -> None:
	class TimeoutResponse(HTTPResponse):
		def read(self) -> bytes:
			raise TimeoutError("body read timed out")

	with pytest.raises(LichessTimeoutError):
		LichessClient(transport=lambda *args: TimeoutResponse(200)).get_user("player")


def test_plugin_package_is_resolvable_from_nvda_global_plugin_namespace() -> None:
	import importlib.util

	assert importlib.util.find_spec("globalPlugins.accessibleLichess.accessible_lichess") is not None


def test_urllib_transport_does_not_read_a_rate_limit_error_body(monkeypatch: pytest.MonkeyPatch) -> None:
	class ErrorBody:
		closed = False

		def read(self, *args):
			raise TimeoutError("429 body should not be read")

		def close(self):
			self.closed = True

	body = ErrorBody()
	headers = Message()
	headers["Retry-After"] = "60"
	error = HTTPError("https://lichess.org/api/user/player", 429, "Too Many Requests", headers, body)
	monkeypatch.setattr("globalPlugins.accessibleLichess.accessible_lichess.lichess.transport.urlopen", lambda *args, **kwargs: (_ for _ in ()).throw(error))
	result = urllib_transport("https://lichess.org/api/user/player", 1.0, {})
	assert result.status_code == 429
	assert result.headers["Retry-After"] == "60"
	assert result.body == b""
	assert body.closed is True


def test_authenticated_client_sends_bearer_token_and_form_post() -> None:
	calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []

	def transport(url: str, timeout: float, headers: dict[str, str], method: str, body: bytes | None) -> HTTPResponse:
		calls.append((url, method, body, headers))
		return response(200, b'{"ok":true}')

	client = AuthenticatedLichessClient("secret-token", transport=transport)
	client.post_form("/api/challenge/example", {"rated": "false", "clock.limit": "300"})
	url, method, body, headers = calls[0]
	assert url == "https://lichess.org/api/challenge/example"
	assert method == "POST"
	assert body == b"rated=false&clock.limit=300"
	assert headers["Authorization"] == "Bearer secret-token"
	assert headers["Content-Type"] == "application/x-www-form-urlencoded"


def test_open_stream_does_not_block_a_regular_authenticated_request() -> None:
	class BlockingStream:
		closed = False

		def __iter__(self):
			return iter(())

		def close(self):
			self.closed = True

	stream_response = HTTPResponse(200, {}, stream=BlockingStream())
	calls: list[tuple[str, str]] = []

	def transport(url: str, timeout: float, headers: dict[str, str], method: str, body: bytes | None) -> HTTPResponse:
		calls.append((url, method))
		return stream_response if "/stream/" in url else response(200, b'{"ok":true}')

	client = AuthenticatedLichessClient("secret-token", transport=transport)
	with client.open_stream("/api/stream/event") as stream:
		assert stream.read_events() == []
		assert client.get_json("/api/account") == {"ok": True}
	assert stream_response.stream.closed is True
	assert [method for _, method in calls] == ["GET", "GET"]


def test_stream_rate_limit_closes_response_and_applies_client_cooldown() -> None:
	class CloseTrackedResponse(HTTPResponse):
		closed = False

		def close(self):
			self.closed = True

	clock = [10.0]
	responses = [CloseTrackedResponse(429, {"Retry-After": "30"}), response(200, b'{"ok":true}')]

	def transport(*args) -> HTTPResponse:
		return responses.pop(0)

	client = AuthenticatedLichessClient("secret-token", transport=transport, clock=lambda: clock[0])
	with pytest.raises(LichessRateLimitError):
		client.open_stream("/api/stream/event")
	assert len(responses) == 1
	with pytest.raises(LichessRateLimitError) as exc:
		client.get_json("/api/account")
	assert exc.value.retry_after == "60"
	assert len(responses) == 1


@pytest.mark.parametrize("retry_after", ["Infinity", "inf", "nan", "-1", "abc", ""])
def test_non_finite_retry_after_cannot_poison_authenticated_client(retry_after: str) -> None:
	clock = [10.0]
	responses = [response(429, b"{}", {"Retry-After": retry_after}), response(200, b'{"ok":true}')]

	def transport(*_args) -> HTTPResponse:
		return responses.pop(0)

	client = AuthenticatedLichessClient("secret-token", transport=transport, clock=lambda: clock[0])
	with pytest.raises(LichessRateLimitError):
		client.get_json("/api/account")

	# The fallback cooldown is finite and the client recovers instead of raising OverflowError.
	clock[0] = 10.0 + 60.5
	assert client.get_json("/api/account") == {"ok": True}


def test_infinite_stored_cooldown_is_repaired_before_the_next_request() -> None:
	client = AuthenticatedLichessClient("secret-token", transport=lambda *_args: response(200, b"{}"))
	client._cooldown_until = float("inf")
	with pytest.raises(LichessRateLimitError):
		client.get_json("/api/account")


def test_urllib_streaming_transport_sets_read_timeout_after_connect(monkeypatch):
	import http.client

	from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import (
		urllib_streaming_transport,
	)

	events = []

	class FakeSock:
		def settimeout(self, timeout):
			events.append(("settimeout", timeout))

		def close(self):
			pass

	class FakeRawResponse:
		def __init__(self):
			self.status = 200
			self.code = 200
			self.reason = "OK"
			self.headers = {"Content-Type": "application/x-chess-pgn"}
			self.msg = self.headers
			self._lines = [b"\n", b'[Event "Round 1"]\n']

		def info(self):
			return self.headers

		def __iter__(self):
			return iter(self._lines)

		def read(self):
			return b"".join(self._lines)

		def close(self):
			events.append(("resp_close",))

	class FakeHTTPSConnection:
		debuglevel = 0
		_http_vsn = 11

		def __init__(self, host, port=None, timeout=None, context=None):
			events.append(("connect_init", host, port, timeout))
			self.sock = FakeSock()

		def set_debuglevel(self, level):
			pass

		def request(self, method, target, body=None, headers=None, *, encode_chunked=False):
			events.append(("request", method, target))

		def getresponse(self):
			events.append(("getresponse",))
			return FakeRawResponse()

		def close(self):
			events.append(("conn_close",))

	monkeypatch.setattr(http.client, "HTTPSConnection", FakeHTTPSConnection)
	response = urllib_streaming_transport(
		"https://lichess.org/api/stream/broadcast/round/round001.pgn",
		5.0,
		{"Accept": "application/x-chess-pgn"},
		"GET",
		None,
		read_timeout=75.0,
	)
	assert list(response.iter_lines()) == [b"\n", b'[Event "Round 1"]\n']
	response.close()
	assert events == [
		("connect_init", "lichess.org", None, 5.0),
		("request", "GET", "/api/stream/broadcast/round/round001.pgn"),
		("getresponse",),
		("settimeout", 75.0),
		("resp_close",),
	]


def test_urllib_streaming_transport_applies_read_timeout_when_getresponse_clears_sock(monkeypatch):
	import http.client

	from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import (
		urllib_streaming_transport,
	)

	events = []

	class FakeSock:
		def settimeout(self, timeout):
			events.append(("settimeout", timeout))

		def close(self):
			pass

	class FakeRawResponse:
		def __init__(self):
			self.status = 200
			self.code = 200
			self.reason = "OK"
			self.headers = {"Content-Type": "application/x-chess-pgn", "Connection": "close"}
			self.msg = self.headers
			self._lines = [b'[Event "Round 1"]\n']

		def info(self):
			return self.headers

		def __iter__(self):
			return iter(self._lines)

		def read(self):
			return b"".join(self._lines)

		def close(self):
			events.append(("resp_close",))

	class FakeHTTPConnection:
		debuglevel = 0

		def __init__(self, host, port=None, timeout=None):
			events.append(("open_budget", timeout))
			self.sock = FakeSock()

		def set_debuglevel(self, level):
			pass

		def request(self, method, target, body=None, headers=None, *, encode_chunked=False):
			events.append(("request", method, target))

		def getresponse(self):
			events.append(("getresponse",))
			# Simulate Connection: close clearing connection.sock during getresponse().
			self.sock = None
			return FakeRawResponse()

		def close(self):
			events.append(("conn_close",))

	monkeypatch.setattr(http.client, "HTTPConnection", FakeHTTPConnection)
	response = urllib_streaming_transport(
		"http://lichess.org/api/stream/broadcast/round/round001.pgn",
		3.5,
		{"Accept": "application/x-chess-pgn"},
		"GET",
		None,
		read_timeout=75.0,
	)
	assert list(response.iter_lines()) == [b'[Event "Round 1"]\n']
	response.close()
	assert events == [
		("open_budget", 3.5),
		("request", "GET", "/api/stream/broadcast/round/round001.pgn"),
		("getresponse",),
		("settimeout", 75.0),
		("resp_close",),
	]


def test_authenticated_client_open_text_stream_uses_streaming_transport_for_read_timeout(monkeypatch):
	from globalPlugins.accessibleLichess.accessible_lichess.lichess import client as client_module
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse

	calls = []

	def fake_streaming_transport(url, connect_timeout, headers, method, body, *, read_timeout=None):
		calls.append((url, connect_timeout, method, read_timeout))
		return HTTPResponse(200, {}, b'[Event "Round 1"]\n')

	monkeypatch.setattr(client_module, "urllib_streaming_transport", fake_streaming_transport)
	client = AuthenticatedLichessClient("token-123", timeout=5.0)
	stream = client.open_text_stream("/api/stream/broadcast/round/round001.pgn", read_timeout=75.0)
	assert list(stream.iter_lines()) == ['[Event "Round 1"]']
	stream.close()
	assert calls == [
		("https://lichess.org/api/stream/broadcast/round/round001.pgn", 5.0, "GET", 75.0)
	]
