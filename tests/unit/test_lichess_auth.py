from __future__ import annotations

import socket
import threading
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.auth import (
	AUTHORIZATION_SCOPES,
	PUZZLE_SCOPES,
	RACER_SCOPES,
	REQUIRED_SCOPES,
	SOCIAL_SCOPES,
	LichessOAuth,
	OAuthError,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessHTTPError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse


class MemoryCredentials:
	def __init__(self):
		self.token: str | None = None

	def load(self) -> str | None:
		return self.token

	def save(self, token: str) -> None:
		self.token = token

	def clear(self) -> None:
		self.token = None


def test_authorization_url_uses_pkce_s256_and_minimum_online_scopes() -> None:
	oauth = LichessOAuth("chessbeacon-nvda", MemoryCredentials(), transport=lambda *args: HTTPResponse(200))
	request = oauth.begin("http://127.0.0.1:43121/callback")
	query = parse_qs(urlsplit(request.authorization_url).query)
	assert query["response_type"] == ["code"]
	assert query["code_challenge_method"] == ["S256"]
	assert query["code_challenge"]
	assert query["scope"] == [
		"board:play challenge:read challenge:write study:read follow:read follow:write puzzle:read puzzle:write"
	]
	assert query["state"] == [request.state]


def test_racer_permission_is_requested_only_for_an_explicit_racer_authorization() -> None:
	oauth = LichessOAuth("chessbeacon-nvda", MemoryCredentials(), transport=lambda *args: HTTPResponse(200))
	request = oauth.begin("http://127.0.0.1:43121/callback", scopes=AUTHORIZATION_SCOPES + RACER_SCOPES)
	query = parse_qs(urlsplit(request.authorization_url).query)
	assert query["scope"][0].endswith("racer:write")
	with pytest.raises(ValueError):
		oauth.begin("http://127.0.0.1:43121/callback", scopes=RACER_SCOPES)


def test_callback_state_mismatch_does_not_exchange_or_store_token() -> None:
	calls: list[str] = []

	def transport(url, timeout, headers, method, body):
		calls.append(url)
		return HTTPResponse(200, {}, b"{}")

	credentials = MemoryCredentials()
	oauth = LichessOAuth("chessbeacon-nvda", credentials, transport=transport)
	request = oauth.begin("http://127.0.0.1:43121/callback")
	with pytest.raises(OAuthError, match="state"):
		oauth.complete(request, "http://127.0.0.1:43121/callback?code=auth-code&state=wrong")
	assert calls == []
	assert credentials.load() is None


def test_successful_callback_checks_scope_and_account_before_persisting() -> None:
	credentials = MemoryCredentials()
	calls: list[tuple[str, str, bytes | None]] = []

	def transport(url, timeout, headers, method, body):
		calls.append((url, method, body))
		if url.endswith("/api/token"):
			return HTTPResponse(200, {}, b'{"access_token":"secret-token","token_type":"bearer","expires_in":3600}')
		if url.endswith("/api/token/test"):
			return HTTPResponse(200, {}, b'{"secret-token":{"userId":"chessuser","scopes":"board:play,challenge:read,challenge:write,study:read","expires":null}}')
		if url.endswith("/api/account"):
			return HTTPResponse(
				200,
				{},
				b'{"id":"chessuser","username":"ChessUser","perfs":{"bullet":{"rating":1200},'
				b'"blitz":{"rating":1500},"rapid":{"rating":1700},"classical":{"rating":1800}}}',
			)
		raise AssertionError(url)

	oauth = LichessOAuth("chessbeacon-nvda", credentials, transport=transport)
	request = oauth.begin("http://127.0.0.1:43121/callback")
	account = oauth.complete(request, f"http://127.0.0.1:43121/callback?code=auth-code&state={request.state}")
	assert (account.id, account.username) == ("chessuser", "ChessUser")
	assert account.perf_ratings == (("bullet", 1200), ("blitz", 1500), ("rapid", 1700), ("classical", 1800))
	assert credentials.load() == "secret-token"
	assert calls[0][1] == "POST"
	assert b"code_verifier=" in (calls[0][2] or b"")


def test_missing_board_scope_does_not_persist_token() -> None:
	credentials = MemoryCredentials()

	def transport(url, timeout, headers, method, body):
		if url.endswith("/api/token"):
			return HTTPResponse(200, {}, b'{"access_token":"secret-token","token_type":"bearer","expires_in":3600}')
		if url.endswith("/api/token/test"):
			return HTTPResponse(200, {}, b'{"secret-token":{"userId":"chessuser","scopes":"challenge:read,challenge:write","expires":null}}')
		return HTTPResponse(200, {}, b'{"id":"chessuser","username":"ChessUser"}')

	oauth = LichessOAuth("chessbeacon-nvda", credentials, transport=transport)
	request = oauth.begin("http://127.0.0.1:43121/callback")
	with pytest.raises(OAuthError, match="scope"):
		oauth.complete(request, f"http://127.0.0.1:43121/callback?code=auth-code&state={request.state}")
	assert credentials.load() is None


def test_missing_broadcast_read_scope_does_not_persist_token() -> None:
	credentials = MemoryCredentials()

	def transport(url, timeout, headers, method, body):
		if url.endswith("/api/token"):
			return HTTPResponse(200, {}, b'{"access_token":"secret-token","token_type":"bearer","expires_in":3600}')
		if url.endswith("/api/token/test"):
			return HTTPResponse(200, {}, b'{"secret-token":{"userId":"chessuser","scopes":"board:play,challenge:read,challenge:write","expires":null}}')
		return HTTPResponse(200, {}, b'{"id":"chessuser","username":"ChessUser"}')

	oauth = LichessOAuth("chessbeacon-nvda", credentials, transport=transport)
	request = oauth.begin("http://127.0.0.1:43121/callback")
	with pytest.raises(OAuthError, match="scope"):
		oauth.complete(request, f"http://127.0.0.1:43121/callback?code=auth-code&state={request.state}")
	assert credentials.load() is None


def test_logout_revokes_token_and_clears_protected_store() -> None:
	credentials = MemoryCredentials()
	credentials.save("secret-token")
	calls: list[tuple[str, str]] = []

	def transport(url, timeout, headers, method, body):
		calls.append((url, method))
		return HTTPResponse(204)

	oauth = LichessOAuth("chessbeacon-nvda", credentials, transport=transport)
	oauth.logout()
	assert calls == [("https://lichess.org/api/token", "DELETE")]
	assert credentials.load() is None


def test_logout_clears_local_token_when_remote_revocation_fails() -> None:
	credentials = MemoryCredentials()
	credentials.save("secret-token")
	oauth = LichessOAuth(
		"chessbeacon-nvda",
		credentials,
		transport=lambda *_args: HTTPResponse(500),
	)

	with pytest.raises(LichessHTTPError):
		oauth.logout()

	assert credentials.load() is None


def test_authorize_uses_loopback_callback_and_system_browser() -> None:
	credentials = MemoryCredentials()

	def transport(url, timeout, headers, method, body):
		if url.endswith("/api/token"):
			return HTTPResponse(200, {}, b'{"access_token":"secret-token","token_type":"bearer","expires_in":3600}')
		if url.endswith("/api/token/test"):
			return HTTPResponse(200, {}, b'{"secret-token":{"userId":"chessuser","scopes":"board:play,challenge:read,challenge:write,study:read"}}')
		return HTTPResponse(200, {}, b'{"id":"chessuser","username":"ChessUser"}')

	oauth = LichessOAuth("chessbeacon-nvda", credentials, transport=transport)
	callback_thread: list[threading.Thread] = []

	def browser_open(authorization_url: str) -> bool:
		query = parse_qs(urlsplit(authorization_url).query)
		redirect_uri, state = query["redirect_uri"][0], query["state"][0]
		def deliver_callback():
			urlopen(f"{redirect_uri}?" + urlencode({"code": "local-code", "state": state}), timeout=2).close()
		thread = threading.Thread(target=deliver_callback)
		thread.start()
		callback_thread.append(thread)
		return True

	account = oauth.authorize(browser_open=browser_open, callback_timeout=2)
	callback_thread[0].join(2)
	assert account.username == "ChessUser"
	assert credentials.load() == "secret-token"


def test_authorize_honors_cancellation_while_waiting_for_browser_callback() -> None:
	oauth = LichessOAuth("chessbeacon-nvda", MemoryCredentials(), transport=lambda *args: HTTPResponse(200))
	cancel = threading.Event()
	cancel.set()
	with pytest.raises(OAuthError, match="canceled"):
		oauth.authorize(browser_open=lambda _url: True, cancel_event=cancel)


def _redirect_and_state(authorization_url: str) -> tuple[str, str]:
	query = parse_qs(urlsplit(authorization_url).query)
	return query["redirect_uri"][0], query["state"][0]


def test_authorize_times_out_when_a_client_never_completes_its_request() -> None:
	"""A local connection that stalls mid-request must not outlive the deadline."""
	oauth = LichessOAuth("chessbeacon-nvda", MemoryCredentials(), transport=lambda *args: HTTPResponse(200))
	held: list[socket.socket] = []

	def browser_open(authorization_url: str) -> bool:
		redirect, _state = _redirect_and_state(authorization_url)
		port = urlsplit(redirect).port
		assert port is not None
		held.append(socket.create_connection(("127.0.0.1", port), timeout=2))
		return True

	started = monotonic()
	with pytest.raises(OAuthError, match="Timed out"):
		oauth.authorize(browser_open=browser_open, callback_timeout=1.0)
	elapsed = monotonic() - started
	for connection in held:
		connection.close()

	assert elapsed < 4


def test_authorize_ignores_a_callback_with_the_wrong_state_and_still_completes() -> None:
	credentials = MemoryCredentials()

	def transport(url, timeout, headers, method, body):
		if url.endswith("/api/token"):
			return HTTPResponse(200, {}, b'{"access_token":"secret-token","token_type":"bearer","expires_in":3600}')
		if url.endswith("/api/token/test"):
			return HTTPResponse(200, {}, b'{"secret-token":{"userId":"chessuser","scopes":"board:play,challenge:read,challenge:write,study:read"}}')
		return HTTPResponse(200, {}, b'{"id":"chessuser","username":"ChessUser"}')

	oauth = LichessOAuth("chessbeacon-nvda", credentials, transport=transport)
	rejected: list[int] = []
	threads: list[threading.Thread] = []

	def browser_open(authorization_url: str) -> bool:
		redirect, state = _redirect_and_state(authorization_url)

		def deliver() -> None:
			with pytest.raises(HTTPError) as error:
				urlopen(f"{redirect}?code=evil&state=wrong", timeout=2)
			rejected.append(error.value.code)
			urlopen(f"{redirect}?code=local-code&state={state}", timeout=2).close()

		thread = threading.Thread(target=deliver)
		thread.start()
		threads.append(thread)
		return True

	account = oauth.authorize(browser_open=browser_open, callback_timeout=5)
	for thread in threads:
		thread.join(5)

	assert rejected == [403]
	assert account.username == "ChessUser"
	assert credentials.load() == "secret-token"


def test_cancelled_sign_in_stores_no_credential() -> None:
	credentials = MemoryCredentials()
	calls: list[str] = []

	def transport(url, timeout, headers, method, body):
		calls.append(url)
		return HTTPResponse(200, {}, b"{}")

	oauth = LichessOAuth("chessbeacon-nvda", credentials, transport=transport)
	request = oauth.begin("http://127.0.0.1:43121/callback")
	cancel = threading.Event()
	cancel.set()

	with pytest.raises(OAuthError, match="canceled"):
		oauth.complete(request, f"http://127.0.0.1:43121/callback?code=auth-code&state={request.state}", cancel_event=cancel)

	assert credentials.load() is None
	assert calls == []


def test_cancelled_during_token_exchange_still_commits_nothing() -> None:
	credentials = MemoryCredentials()
	calls: list[str] = []
	cancel = threading.Event()

	def transport(url, timeout, headers, method, body):
		calls.append(url)
		if url.endswith("/api/token"):
			cancel.set()
			return HTTPResponse(200, {}, b'{"access_token":"secret-token","token_type":"bearer"}')
		return HTTPResponse(200, {}, b'{"secret-token":{"userId":"chessuser","scopes":"board:play"}}')

	oauth = LichessOAuth("chessbeacon-nvda", credentials, transport=transport)
	request = oauth.begin("http://127.0.0.1:43121/callback")

	with pytest.raises(OAuthError, match="canceled"):
		oauth.complete(request, f"http://127.0.0.1:43121/callback?code=auth-code&state={request.state}", cancel_event=cancel)

	assert credentials.load() is None
	assert not any(call.endswith("/api/token/test") for call in calls)

def test_older_token_without_social_scopes_still_validates_for_gameplay() -> None:
	"""A token saved before the social scopes existed must keep working."""
	credentials = MemoryCredentials()
	credentials.save("saved-token")

	def transport(url, timeout, headers, method, body):
		if url.endswith("/api/token/test"):
			return HTTPResponse(
				200,
				{},
				b'{"saved-token":{"userId":"chessuser","scopes":"board:play,challenge:read,challenge:write,study:read"}}',
			)
		if url.endswith("/api/account"):
			return HTTPResponse(200, {}, b'{"id":"chessuser","username":"ChessUser"}')
		raise AssertionError(url)

	oauth = LichessOAuth("chessbeacon-nvda", credentials, transport=transport)
	validated = oauth.validate_saved_account()
	assert validated is not None
	assert validated.granted_scopes == frozenset(REQUIRED_SCOPES)
	assert validated.granted_scopes.isdisjoint(SOCIAL_SCOPES)


def test_social_scopes_are_requested_but_not_required() -> None:
	assert set(SOCIAL_SCOPES) <= set(AUTHORIZATION_SCOPES)
	assert set(SOCIAL_SCOPES).isdisjoint(REQUIRED_SCOPES)
	assert "board:play" in REQUIRED_SCOPES
	assert set(PUZZLE_SCOPES) <= set(AUTHORIZATION_SCOPES)
	assert set(PUZZLE_SCOPES).isdisjoint(REQUIRED_SCOPES)
	assert "racer:write" not in AUTHORIZATION_SCOPES
	assert "racer:write" not in REQUIRED_SCOPES
