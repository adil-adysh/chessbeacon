from __future__ import annotations

import asyncio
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

from ..application.lichess_platform import RequestPriority
from .async_client import AsyncAuthenticatedLichessClient
from .async_gateway import AsyncLichessApiGateway
from .async_transport import AsyncLichessTransport
from .client import (
	AuthenticatedLichessClient,
	LichessAPIError,
	LichessClient,
	LichessConnectionError,
	LichessHTTPError,
	LichessRateLimitError,
	LichessTimeoutError,
)
from .credentials import WindowsCredentialStore
from .gateway import RequestIdentity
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


class OAuthTransientError(OAuthError):
	"""Raised when token validation fails due to temporary connectivity or server issues."""

	def __init__(self, message: str, *, retry_after: str | None = None) -> None:
		super().__init__(message)
		self.retry_after = retry_after


class OAuthRevokedError(OAuthError):
	"""Raised when a saved token is invalid, expired, or revoked on Lichess."""


class OAuthMissingScopeError(OAuthError):
	"""Raised when a valid token lacks one or more required scopes."""

	def __init__(
		self,
		message: str,
		*,
		granted_scopes: frozenset[str] = frozenset(),
		missing_scopes: frozenset[str] = frozenset(),
	) -> None:
		super().__init__(message)
		self.granted_scopes = granted_scopes
		self.missing_scopes = missing_scopes


@dataclass(frozen=True)
class ValidatedAccount:
	"""Verified Lichess account together with its server-confirmed scopes."""

	account: LichessAccount
	granted_scopes: frozenset[str]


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


class _CallbackServer(http.server.HTTPServer):
	"""Loopback server that bounds every accepted connection by the authorization deadline."""

	def __init__(self) -> None:
		self.expected_state = ""
		self.deadline = 0.0
		self.callback_url: str | None = None
		self.callback_received = threading.Event()
		super().__init__(("127.0.0.1", 0), _CallbackHandler)

	def get_request(self):
		# An accepted socket is blocking by default, so a client that never finishes its
		# request line would otherwise hold the sign-in worker past the deadline.
		request, address = super().get_request()
		request.settimeout(max(0.2, min(1.0, self.deadline - monotonic())))
		return request, address

	def handle_error(self, request, client_address) -> None:
		"""A stalled or hostile local connection must not print into NVDA's stderr."""
		return


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
	server: _CallbackServer

	def do_GET(self) -> None:
		parts = urlsplit(self.path)
		if parts.path != "/callback":
			self._respond(404, "Not found.")
			return
		query = parse_qs(parts.query, keep_blank_values=True)
		if query.get("state", [None]) != [self.server.expected_state]:
			# Not our authorization response: keep waiting for the real one.
			self._respond(403, "This sign-in response was not for ChessBeacon.")
			return
		self.server.callback_url = f"http://127.0.0.1:{self.server.server_port}{self.path}"
		self.server.callback_received.set()
		self._respond(200, "ChessBeacon received the Lichess sign-in response. You can return to NVDA.")

	def _respond(self, status: int, message: str) -> None:
		body = message.encode("utf-8")
		self.send_response(status)
		self.send_header("Content-Type", "text/plain; charset=utf-8")
		self.send_header("Content-Length", str(len(body)))
		self.end_headers()
		self.wfile.write(body)

	def log_message(self, format: str, *args: object) -> None:
		return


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
		server = _CallbackServer()
		try:
			redirect_uri = f"http://127.0.0.1:{server.server_port}/callback"
			request = self.begin(redirect_uri)
			server.expected_state = request.state
			server.deadline = monotonic() + callback_timeout
			if not browser_open(request.authorization_url):
				raise OAuthError("Could not open the system browser for Lichess sign-in")
			while not server.callback_received.is_set():
				if cancel_event is not None and cancel_event.is_set():
					raise OAuthError("Lichess sign-in was canceled")
				remaining = server.deadline - monotonic()
				if remaining <= 0:
					raise OAuthError("Timed out waiting for Lichess sign-in")
				server.timeout = min(1.0, remaining)
				server.handle_request()
			callback_url = server.callback_url
			if callback_url is None:
				raise OAuthError("Lichess sign-in did not deliver a callback")
			return self.complete(request, callback_url, cancel_event=cancel_event)
		finally:
			server.server_close()

	def complete(
		self,
		request: AuthorizationRequest,
		callback_url: str,
		*,
		cancel_event: threading.Event | None = None,
	) -> LichessAccount:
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
		self._raise_if_canceled(cancel_event)
		token = self._exchange_code(request, code[0])
		self._raise_if_canceled(cancel_event)
		account = self._validate_token(token)
		# The credential commit boundary: a cancelled sign-in stores nothing.
		self._raise_if_canceled(cancel_event)
		self._credentials.save(token)
		return account

	@staticmethod
	def _raise_if_canceled(cancel_event: threading.Event | None) -> None:
		if cancel_event is not None and cancel_event.is_set():
			raise OAuthError("Lichess sign-in was canceled")

	def has_saved_credentials(self) -> bool:
		return bool(self._credentials.load())

	def current_account(self) -> LichessAccount:
		token = self._credentials.load()
		if not token:
			raise OAuthError("No Lichess account is connected")
		return self._validate_token_details(token).account

	def validate_saved_account(self) -> ValidatedAccount | None:
		"""Validate a saved token, distinguishing transient errors from revoked or under-scoped tokens."""
		token = self._credentials.load()
		if not token:
			return None
		return self._validate_token_details(token)

	def clear_saved_credentials(self) -> None:
		"""Clear local credentials only (without remote revocation)."""
		self._credentials.clear()

	def saved_token(self) -> str | None:
		"""Return the saved access token, if any (a short native credential read)."""
		return self._credentials.load()

	def authenticated_client(self) -> AuthenticatedLichessClient:
		token = self._credentials.load()
		if not token:
			raise OAuthError("No Lichess account is connected")
		return AuthenticatedLichessClient(token, transport=self._transport, timeout=self._timeout)

	def _validate_token(self, token: str) -> LichessAccount:
		return self._validate_token_details(token).account

	def _validate_token_details(self, token: str) -> ValidatedAccount:
		client = AuthenticatedLichessClient(token, transport=self._transport, timeout=self._timeout)
		try:
			validation = client.post_text("/api/token/test", token)
			token_records: Any = json.loads(validation.decode("utf-8"))
		except LichessRateLimitError as error:
			raise OAuthTransientError(
				f"Could not reach Lichess to verify the saved account: {error}",
				retry_after=error.retry_after,
			) from error
		except (LichessTimeoutError, LichessConnectionError, OSError, TimeoutError) as error:
			raise OAuthTransientError(f"Could not reach Lichess to verify the saved account: {error}") from error
		except LichessHTTPError as error:
			if error.status_code == 401:
				raise OAuthRevokedError("Lichess rejected the saved access token") from error
			if error.status_code >= 500 or error.status_code in {408, 425, 429}:
				raise OAuthTransientError(f"Lichess account verification is temporarily unavailable ({error.status_code})") from error
			raise OAuthError("Lichess token validation response was invalid") from error
		except (UnicodeDecodeError, json.JSONDecodeError, ValueError, LichessAPIError) as error:
			raise OAuthError("Lichess token validation response was invalid") from error
		if not isinstance(token_records, dict):
			raise OAuthError("Lichess token validation response was invalid")
		token_info = token_records.get(token)
		if not isinstance(token_info, dict):
			raise OAuthRevokedError("Lichess did not validate the access token")
		returned_scopes = token_info.get("scopes")
		if not isinstance(returned_scopes, str):
			raise OAuthError("Lichess token response omitted granted scopes")
		granted = frozenset(scope for scope in returned_scopes.split(",") if scope)
		missing = frozenset(self._scopes) - granted
		if missing:
			raise OAuthMissingScopeError(
				"Lichess access token is missing required scopes",
				granted_scopes=granted,
				missing_scopes=missing,
			)
		try:
			account_data = client.get_json("/api/account")
		except LichessRateLimitError as error:
			raise OAuthTransientError(
				f"Could not reach Lichess account profile: {error}",
				retry_after=error.retry_after,
			) from error
		except (LichessTimeoutError, LichessConnectionError, OSError, TimeoutError) as error:
			raise OAuthTransientError(f"Could not reach Lichess account profile: {error}") from error
		except LichessHTTPError as error:
			if error.status_code == 401:
				raise OAuthRevokedError("Lichess rejected the saved access token") from error
			if error.status_code >= 500 or error.status_code in {408, 425, 429}:
				raise OAuthTransientError(f"Lichess account verification is temporarily unavailable ({error.status_code})") from error
			raise OAuthError("Could not validate the Lichess account") from error
		except (ValueError, LichessAPIError) as error:
			raise OAuthError("Could not validate the Lichess account") from error
		if not isinstance(account_data, dict):
			raise OAuthError("Lichess account response was invalid")
		account_id = account_data.get("id")
		username = account_data.get("username")
		if not isinstance(account_id, str) or not isinstance(username, str):
			raise OAuthError("Lichess account response omitted id or username")
		if token_info.get("userId") != account_id:
			raise OAuthRevokedError("Lichess account does not match the validated token")
		return ValidatedAccount(LichessAccount(account_id, username), granted)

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


class AsyncLichessOAuthLogout:
	"""Coroutine credential revocation for the runtime path.

	The credential store is a native Win32 API, so the two credential calls run
	through ``asyncio.to_thread``; only the revocation request is asynchronous.
	The token is cleared even when revocation fails, exactly like
	:meth:`LichessOAuth.logout`: signing out locally must not depend on the
	network.
	"""

	def __init__(
		self,
		oauth: LichessOAuth,
		transport: AsyncLichessTransport,
		*,
		gateway: AsyncLichessApiGateway | None = None,
	) -> None:
		self._oauth = oauth
		self._transport = transport
		self._gateway = gateway

	async def logout(self, *, priority: RequestPriority = RequestPriority.RECONCILIATION) -> None:
		"""Revoke the saved token remotely, then clear it locally."""
		token = await asyncio.to_thread(self._oauth.saved_token)
		try:
			if not token:
				return
			api = AsyncAuthenticatedLichessClient(self._transport, token)
			if self._gateway is None:
				await api.delete("/api/token")
				return
			await self._gateway.execute(
				RequestIdentity(
					method="DELETE",
					endpoint="/api/token",
					account_partition="saved",
					auth_partition="saved",
					semantics="mutation",
				),
				lambda: api.delete("/api/token"),
				priority=priority,
				deduplicable=False,
			)
		finally:
			await asyncio.to_thread(self._oauth.clear_saved_credentials)
