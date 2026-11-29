from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets
import threading
import webbrowser
from dataclasses import dataclass
from time import monotonic
from typing import Any, Protocol
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from .client import AuthenticatedLichessClient, LichessAPIError, LichessClient
from .credentials import WindowsCredentialStore
from .transport import RequestTransport, urllib_request_transport

OAUTH_URL = "https://lichess.org/oauth"
TOKEN_URL = "https://lichess.org/api/token"
AUTHORIZATION_SCOPES = ("board:play", "challenge:read", "challenge:write", "study:read")


class Credentials(Protocol):
	def load(self) -> str | None: ...

	def save(self, token: str) -> None: ...

	def clear(self) -> None: ...


class OAuthError(RuntimeError):
	"""OAuth callback, token, scope, or account validation failed."""


@dataclass(frozen=True)
class AuthorizationRequest:
	authorization_url: str
	state: str
	code_verifier: str
	redirect_uri: str


@dataclass(frozen=True)
class LichessAccount:
	id: str
	username: str


class LichessOAuth:
	"""OAuth Authorization Code with PKCE for an unregistered public desktop client."""

	def __init__(
		self,
		client_id: str,
		credentials: Credentials | None = None,
		*,
		transport: RequestTransport = urllib_request_transport,
		timeout: float = 10.0,
		scopes: tuple[str, ...] = AUTHORIZATION_SCOPES,
	):
		if not client_id.strip():
			raise ValueError("client_id must not be empty")
		if timeout <= 0:
			raise ValueError("timeout must be greater than zero")
		if "board:play" not in scopes:
			raise ValueError("online gameplay requires the board:play scope")
		self._client_id = client_id
		self._credentials = credentials or WindowsCredentialStore()
		self._transport = transport
		self._timeout = timeout
		self._scopes = scopes

	def begin(self, redirect_uri: str) -> AuthorizationRequest:
		parts = urlsplit(redirect_uri)
		if parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost", "::1"} or not parts.port:
			raise ValueError("redirect_uri must be an HTTP loopback URI with a port")
		verifier = secrets.token_urlsafe(64)
		state = secrets.token_urlsafe(32)
		challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
		query = urlencode(
			{
				"client_id": self._client_id,
				"redirect_uri": redirect_uri,
				"response_type": "code",
				"scope": " ".join(self._scopes),
				"code_challenge_method": "S256",
				"code_challenge": challenge,
				"state": state,
			}
		)
		return AuthorizationRequest(f"{OAUTH_URL}?{query}", state, verifier, redirect_uri)

	def authorize(
		self,
		*,
		browser_open=webbrowser.open,
		callback_timeout: float = 180.0,
		cancel_event: threading.Event | None = None,
	) -> LichessAccount:
		"""Open the system browser and receive the redirect on an ephemeral loopback port."""
		if callback_timeout <= 0:
			raise ValueError("callback_timeout must be greater than zero")
		callback: dict[str, str] = {}
		callback_received = threading.Event()
		server_ref: list[http.server.HTTPServer] = []

		class CallbackHandler(http.server.BaseHTTPRequestHandler):
			def do_GET(self) -> None:
				if urlsplit(self.path).path != "/callback":
					self.send_error(404)
					return
				callback["url"] = f"http://127.0.0.1:{server_ref[0].server_port}{self.path}"
				callback_received.set()
				body = b"ChessBeacon received the Lichess sign-in response. You can return to NVDA."
				self.send_response(200)
				self.send_header("Content-Type", "text/plain; charset=utf-8")
				self.send_header("Content-Length", str(len(body)))
				self.end_headers()
				self.wfile.write(body)

			def log_message(self, format: str, *args: object) -> None:
				return

		server = http.server.HTTPServer(("127.0.0.1", 0), CallbackHandler)
		server_ref.append(server)
		redirect_uri = f"http://127.0.0.1:{server.server_port}/callback"
		request = self.begin(redirect_uri)
		deadline = monotonic() + callback_timeout
		try:
			if not browser_open(request.authorization_url):
				raise OAuthError("Could not open the system browser for Lichess sign-in")
			while not callback_received.is_set():
				if cancel_event is not None and cancel_event.is_set():
					raise OAuthError("Lichess sign-in was canceled")
				remaining = deadline - monotonic()
				if remaining <= 0:
					raise OAuthError("Timed out waiting for Lichess sign-in")
				server.timeout = min(1.0, remaining)
				server.handle_request()
			return self.complete(request, callback["url"])
		finally:
			server.server_close()

	def complete(self, request: AuthorizationRequest, callback_url: str) -> LichessAccount:
		callback = urlsplit(callback_url)
		redirect = urlsplit(request.redirect_uri)
		if urlunsplit((callback.scheme, callback.netloc, callback.path, "", "")) != urlunsplit(
			(redirect.scheme, redirect.netloc, redirect.path, "", "")
		):
			raise OAuthError("OAuth callback did not match the requested redirect URI")
		query = parse_qs(callback.query, keep_blank_values=True)
		if query.get("error"):
			raise OAuthError("Lichess authorization was not completed")
		if query.get("state", [None]) != [request.state]:
			raise OAuthError("OAuth state validation failed")
		code = query.get("code", [None])
		if len(code) != 1 or not code[0]:
			raise OAuthError("OAuth callback did not include an authorization code")
		token = self._exchange_code(request, code[0])
		account = self._validate_token(token)
		self._credentials.save(token)
		return account

	def current_account(self) -> LichessAccount:
		token = self._credentials.load()
		if not token:
			raise OAuthError("No Lichess account is connected")
		return self._validate_token(token)

	def authenticated_client(self) -> AuthenticatedLichessClient:
		token = self._credentials.load()
		if not token:
			raise OAuthError("No Lichess account is connected")
		return AuthenticatedLichessClient(token, transport=self._transport, timeout=self._timeout)

	def _validate_token(self, token: str) -> LichessAccount:
		client = AuthenticatedLichessClient(token, transport=self._transport, timeout=self._timeout)
		try:
			validation = client.post_text("/api/token/test", token)
			token_records: Any = json.loads(validation.decode("utf-8"))
		except (UnicodeDecodeError, json.JSONDecodeError, ValueError, LichessAPIError) as error:
			raise OAuthError("Lichess token validation response was invalid") from error
		if not isinstance(token_records, dict):
			raise OAuthError("Lichess token validation response was invalid")
		token_info = token_records.get(token)
		if not isinstance(token_info, dict):
			raise OAuthError("Lichess did not validate the access token")
		returned_scopes = token_info.get("scopes")
		if not isinstance(returned_scopes, str):
			raise OAuthError("Lichess token response omitted granted scopes")
		granted = {scope for scope in returned_scopes.split(",") if scope}
		missing = set(self._scopes) - granted
		if missing:
			raise OAuthError("Lichess access token is missing required scopes")
		try:
			account_data = client.get_json("/api/account")
		except (ValueError, LichessAPIError) as error:
			raise OAuthError("Could not validate the Lichess account") from error
		if not isinstance(account_data, dict):
			raise OAuthError("Lichess account response was invalid")
		account_id = account_data.get("id")
		username = account_data.get("username")
		if not isinstance(account_id, str) or not isinstance(username, str):
			raise OAuthError("Lichess account response omitted id or username")
		if token_info.get("userId") != account_id:
			raise OAuthError("Lichess account does not match the validated token")
		return LichessAccount(account_id, username)

	def logout(self) -> None:
		token = self._credentials.load()
		try:
			if token:
				AuthenticatedLichessClient(
					token, transport=self._transport, timeout=self._timeout
				).delete("/api/token")
		finally:
			self._credentials.clear()

	def _exchange_code(self, request: AuthorizationRequest, code: str) -> str:
		form = urlencode(
			{
				"grant_type": "authorization_code",
				"code": code,
				"code_verifier": request.code_verifier,
				"redirect_uri": request.redirect_uri,
				"client_id": self._client_id,
			}
		).encode("utf-8")
		try:
			response = self._transport(
				TOKEN_URL,
				self._timeout,
				{
					"Accept": "application/json",
					"Content-Type": "application/x-www-form-urlencoded",
					"User-Agent": "AccessibleLichess NVDA add-on",
				},
				"POST",
				form,
			)
		except (OSError, TimeoutError) as error:
			raise OAuthError("Could not connect to Lichess OAuth") from error
		try:
			if response.status_code >= 400:
				LichessClient._raise_http_error(response)
			try:
				data = json.loads(response.read().decode("utf-8"))
			except (UnicodeDecodeError, json.JSONDecodeError) as error:
				raise OAuthError("Lichess OAuth token response was invalid") from error
		finally:
			response.close()
		token_type = data.get("token_type") if isinstance(data, dict) else None
		if not isinstance(token_type, str) or token_type.lower() != "bearer":
			raise OAuthError("Lichess OAuth did not return a bearer token")
		token = data.get("access_token")
		if not isinstance(token, str) or not token or len(token) > 512:
			raise OAuthError("Lichess OAuth token response omitted a valid access token")
		return token
