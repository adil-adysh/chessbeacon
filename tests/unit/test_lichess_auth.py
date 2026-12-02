from __future__ import annotations

import threading
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.auth import (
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
	assert query["scope"] == ["board:play challenge:read challenge:write study:read"]
	assert query["state"] == [request.state]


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
			return HTTPResponse(200, {}, b'{"id":"chessuser","username":"ChessUser"}')
		raise AssertionError(url)

	oauth = LichessOAuth("chessbeacon-nvda", credentials, transport=transport)
	request = oauth.begin("http://127.0.0.1:43121/callback")
	account = oauth.complete(request, f"http://127.0.0.1:43121/callback?code=auth-code&state={request.state}")
	assert (account.id, account.username) == ("chessuser", "ChessUser")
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
