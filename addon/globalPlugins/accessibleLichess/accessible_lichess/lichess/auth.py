from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets
import threading
import webbrowser
from collections.abc import Iterable
from dataclasses import dataclass
from time import monotonic
from typing import Any, Protocol
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from ..application.blocking import EMPTY_CONTEXTS, BlockingContexts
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

# Gameplay, challenge and study permissions are required for the add-on to be
# usable as before; a saved token that lacks one of them is genuinely
# under-scoped.
REQUIRED_SCOPES = ("board:play", "challenge:read", "challenge:write", "study:read")

# Social permissions are requested with every new authorization, but an older
# saved token that predates them must keep working for gameplay and challenges.
SOCIAL_SCOPES = ("follow:read", "follow:write")
PUZZLE_SCOPES = ("puzzle:read", "puzzle:write")
RACER_SCOPES = ("racer:write",)

AUTHORIZATION_SCOPES = REQUIRED_SCOPES + SOCIAL_SCOPES + PUZZLE_SCOPES
REQUESTABLE_SCOPES = AUTHORIZATION_SCOPES + RACER_SCOPES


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
	perf_ratings: tuple[tuple[str, int], ...] = ()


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
		required_scopes: tuple[str, ...] = REQUIRED_SCOPES,
	):
		if not client_id.strip():
			raise ValueError("client_id must not be empty")
		if timeout <= 0:
			raise ValueError("timeout must be greater than zero")
		if "board:play" not in scopes:
			raise ValueError("online gameplay requires the board:play scope")
		if "board:play" not in required_scopes:
			raise ValueError("board:play must remain a required scope")
		if not set(required_scopes) <= set(scopes):
			raise ValueError("required scopes must also be requested")
		self._client_id = client_id
		self._credentials = credentials or WindowsCredentialStore()
		self._transport = transport
		self._timeout = timeout
		self._scopes = scopes
		self._required_scopes = required_scopes

	def begin(self, redirect_uri: str, *, scopes: tuple[str, ...] | None = None) -> AuthorizationRequest:
		parts = urlsplit(redirect_uri)
		if parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost", "::1"} or not parts.port:
			raise ValueError("redirect_uri must be an HTTP loopback URI with a port")
		requested_scopes = self._scopes if scopes is None else tuple(dict.fromkeys(scopes))
		if (
			not requested_scopes
			or not set(self._required_scopes) <= set(requested_scopes)
			or not set(requested_scopes) <= set(REQUESTABLE_SCOPES)
		):
			raise ValueError("authorization scopes must include core permissions and use supported scopes")
		verifier = secrets.token_urlsafe(64)
		state = secrets.token_urlsafe(32)
		challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
		query = urlencode(
			{
				"client_id": self._client_id,
				"redirect_uri": redirect_uri,
				"response_type": "code",
				"scope": " ".join(requested_scopes),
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
		scopes: tuple[str, ...] | None = None,
	) -> LichessAccount:
		"""Open the system browser and receive the redirect on an ephemeral loopback port."""
		return self.authorize_validated(
			browser_open=browser_open,
			callback_timeout=callback_timeout,
			cancel_event=cancel_event,
			scopes=scopes,
		).account

	def authorize_validated(
		self,
		*,
		browser_open=webbrowser.open,
		callback_timeout: float = 180.0,
		cancel_event: threading.Event | None = None,
		scopes: tuple[str, ...] | None = None,
	) -> ValidatedAccount:
		"""Authorize and report the scopes Lichess actually granted with the token."""
		if callback_timeout <= 0:
			raise ValueError("callback_timeout must be greater than zero")
		server = _CallbackServer()
		try:
			redirect_uri = f"http://127.0.0.1:{server.server_port}/callback"
			request = self.begin(redirect_uri, scopes=scopes)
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
			return self.complete_validated(request, callback_url, cancel_event=cancel_event)
		finally:
			server.server_close()

	def complete(
		self,
		request: AuthorizationRequest,
		callback_url: str,
		*,
		cancel_event: threading.Event | None = None,
	) -> LichessAccount:
		return self.complete_validated(request, callback_url, cancel_event=cancel_event).account

	def complete_validated(
		self,
		request: AuthorizationRequest,
		callback_url: str,
		*,
		cancel_event: threading.Event | None = None,
	) -> ValidatedAccount:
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
		validated = self._validate_token_details(token)
		# The credential commit boundary: a cancelled sign-in stores nothing.
		self._raise_if_canceled(cancel_event)
		self._credentials.save(token)
		return validated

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

	@property
	def scopes(self) -> tuple[str, ...]:
		"""The scopes requested from Lichess for a new authorization."""
		return self._scopes

	@property
	def required_scopes(self) -> tuple[str, ...]:
		"""The scopes a saved token must still grant for core functionality."""
		return self._required_scopes

	def authenticated_client(self) -> AuthenticatedLichessClient:
		token = self._credentials.load()
		if not token:
			raise OAuthError("No Lichess account is connected")
		return AuthenticatedLichessClient(token, transport=self._transport, timeout=self._timeout)

	def _validate_token_details(self, token: str) -> ValidatedAccount:
		client = AuthenticatedLichessClient(token, transport=self._transport, timeout=self._timeout)
		try:
			validation = client.post_text("/api/token/test", token)
			token_records: Any = json.loads(validation.decode("utf-8"))
		except (LichessRateLimitError, LichessTimeoutError, LichessConnectionError, LichessHTTPError,
			OSError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError, ValueError,
			LichessAPIError) as error:
			raise_validation_failure(error)
		granted = interpret_token_record(token, token_records, self._required_scopes)
		try:
			account_data: Any = client.get_json("/api/account")
		except (LichessRateLimitError, LichessTimeoutError, LichessConnectionError, LichessHTTPError,
			OSError, TimeoutError, ValueError, LichessAPIError) as error:
			raise_validation_failure(error, profile=True)
		return ValidatedAccount(interpret_account_record(token, token_records, account_data), granted)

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
	on the owned credential context (``BlockingContexts.run_credential``); only
	the revocation request is asynchronous. The token is cleared even when
	revocation fails, exactly like :meth:`LichessOAuth.logout`: signing out
	locally must not depend on the network.
	"""

	def __init__(
		self,
		oauth: LichessOAuth,
		transport: AsyncLichessTransport,
		*,
		gateway: AsyncLichessApiGateway | None = None,
		blocking: BlockingContexts = EMPTY_CONTEXTS,
	) -> None:
		self._oauth = oauth
		self._transport = transport
		self._gateway = gateway
		self._blocking = blocking

	async def logout(self, *, priority: RequestPriority = RequestPriority.RECONCILIATION) -> None:
		"""Revoke the saved token remotely, then clear it locally."""
		token = await self._blocking.run_credential(self._oauth.saved_token)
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
			await self._blocking.run_credential(self._oauth.clear_saved_credentials)


def raise_validation_failure(error: BaseException, *, profile: bool = False) -> None:
	"""Map one credential-validation failure to the OAuth error vocabulary.

	Shared by the thread and coroutine validators, so a revoked, under-scoped,
	rate-limited or unreachable token is classified identically in both.
	"""
	if isinstance(error, LichessRateLimitError):
		raise OAuthTransientError(
			f"Could not reach Lichess {'account profile' if profile else 'to verify the saved account'}: {error}",
			retry_after=error.retry_after,
		) from error
	if isinstance(error, (LichessTimeoutError, LichessConnectionError, TimeoutError, OSError)):
		raise OAuthTransientError(
			f"Could not reach Lichess {'account profile' if profile else 'to verify the saved account'}: {error}"
		) from error
	if isinstance(error, LichessHTTPError):
		if error.status_code == 401:
			raise OAuthRevokedError("Lichess rejected the saved access token") from error
		if error.status_code >= 500 or error.status_code in {408, 425, 429}:
			raise OAuthTransientError(
				f"Lichess account verification is temporarily unavailable ({error.status_code})"
			) from error
	raise OAuthError(
		"Could not validate the Lichess account" if profile else "Lichess token validation response was invalid"
	) from error


def interpret_token_record(token: str, token_records: Any, scopes: Iterable[str]) -> frozenset[str]:
	"""Validate the ``/api/token/test`` record and return the granted scopes."""
	if not isinstance(token_records, dict):
		raise OAuthError("Lichess token validation response was invalid")
	token_info = token_records.get(token)
	if not isinstance(token_info, dict):
		raise OAuthRevokedError("Lichess did not validate the access token")
	returned_scopes = token_info.get("scopes")
	if not isinstance(returned_scopes, str):
		raise OAuthError("Lichess token response omitted granted scopes")
	granted = frozenset(scope for scope in returned_scopes.split(",") if scope)
	missing = frozenset(scopes) - granted
	if missing:
		raise OAuthMissingScopeError(
			"Lichess access token is missing required scopes",
			granted_scopes=granted,
			missing_scopes=missing,
		)
	return granted


def interpret_account_record(token: str, token_records: Any, account_data: Any) -> LichessAccount:
	"""Validate the ``/api/account`` record against the token's owner."""
	if not isinstance(token_records, dict):
		raise OAuthError("Lichess token validation response was invalid")
	if not isinstance(account_data, dict):
		raise OAuthError("Lichess account response was invalid")
	account_id = account_data.get("id")
	username = account_data.get("username")
	if not isinstance(account_id, str) or not isinstance(username, str):
		raise OAuthError("Lichess account response omitted id or username")
	token_info = token_records.get(token)
	if not isinstance(token_info, dict):
		raise OAuthRevokedError("Lichess did not validate the access token")
	if token_info.get("userId") != account_id:
		raise OAuthRevokedError("Lichess account does not match the validated token")
	perfs = account_data.get("perfs")
	ratings: list[tuple[str, int]] = []
	if isinstance(perfs, dict):
		for perf_type in ("bullet", "blitz", "rapid", "classical"):
			perf = perfs.get(perf_type)
			if not isinstance(perf, dict):
				continue
			rating = perf.get("rating")
			if type(rating) is int and 0 <= rating <= 4000:
				ratings.append((perf_type, rating))
	return LichessAccount(account_id, username, tuple(ratings))


class AsyncLichessOAuthValidation:
	"""Coroutine saved-account validation for the runtime restore path.

	The credential read is a native call and runs on the owned credential
	context; the two requests are asynchronous and share the coroutine gateway,
	so a restore in flight can be cancelled like any other task.
	"""

	def __init__(
		self,
		oauth: LichessOAuth,
		transport: AsyncLichessTransport,
		*,
		gateway: AsyncLichessApiGateway | None = None,
		blocking: BlockingContexts = EMPTY_CONTEXTS,
	) -> None:
		self._oauth = oauth
		self._transport = transport
		self._gateway = gateway
		self._blocking = blocking

	async def validate_saved_account(
		self,
		*,
		priority: RequestPriority = RequestPriority.RECONCILIATION,
	) -> ValidatedAccount | None:
		"""Validate the saved token, or return None when there is none."""
		token = await self._blocking.run_credential(self._oauth.saved_token)
		if not token:
			return None
		api = AsyncAuthenticatedLichessClient(self._transport, token)
		validation_path = "/api/token/test"
		account_path = "/api/account"
		try:
			raw = await self._run(
				RequestIdentity(
					method="POST",
					endpoint=validation_path,
					account_partition="saved",
					auth_partition="saved",
					semantics="auth",
				),
				lambda: api.post_text(validation_path, token),
				priority,
			)
			token_records = json.loads(raw.decode("utf-8"))
			granted = interpret_token_record(token, token_records, self._oauth.required_scopes)
			account_data = await self._run(
				RequestIdentity(
					method="GET",
					endpoint=account_path,
					account_partition="saved",
					auth_partition="saved",
					semantics="auth",
				),
				lambda: api.get_json(account_path),
				priority,
			)
			return ValidatedAccount(interpret_account_record(token, token_records, account_data), granted)
		except (
			LichessRateLimitError,
			LichessTimeoutError,
			LichessConnectionError,
			LichessHTTPError,
			OSError,
			TimeoutError,
			UnicodeDecodeError,
			json.JSONDecodeError,
			ValueError,
			LichessAPIError,
		) as error:
			raise_validation_failure(error)

	async def _run(self, identity: RequestIdentity, work, priority: RequestPriority):
		if self._gateway is None:
			return await work()
		return await self._gateway.execute(
			identity,
			work,
			priority=priority,
			deduplicable=False,
		)
