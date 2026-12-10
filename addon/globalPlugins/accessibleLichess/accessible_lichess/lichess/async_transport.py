"""Asynchronous HTTP transport for the Lichess API, built on one shared HTTPX client.

This module owns the *bytes*: connections, TLS, timeouts, streaming responses and
their closure. It deliberately knows nothing about Lichess payloads or account
policy; :mod:`accessible_lichess.lichess.async_client` parses, and the gateway
schedules.

Why HTTPX rather than ``urllib`` on a worker thread:

* a quiet Lichess stream may legitimately stay silent for minutes, so the reader
  must be cancellable without waiting for a socket read timeout;
* cancelling an asyncio task interrupts the read and closes the response inside
  the coroutine that owns it, instead of closing a buffered reader from another
  thread (the original NVDA freeze);
* one client per token keeps connection pooling and TLS session reuse.

All methods are coroutines and must run on the application runtime's loop. The
client is closed through :meth:`AsyncLichessTransport.aclose`, registered as a
runtime shutdown hook by the composition root.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

log = logging.getLogger(__name__)

__all__ = [
	"AsyncHttpResponse",
	"AsyncLichessTransport",
	"HttpTransportRejected",
	"HttpTransportTimeout",
	"HttpTransportUnavailable",
]

DEFAULT_CONNECT_TIMEOUT = 8.0
DEFAULT_READ_TIMEOUT = 20.0
DEFAULT_WRITE_TIMEOUT = 20.0
DEFAULT_POOL_TIMEOUT = 8.0
LICHESS_BASE_URL = "https://lichess.org"


class HttpTransportUnavailable(OSError):
	"""Connection-level failure (DNS, refused, reset, TLS) — retryable."""


class HttpTransportTimeout(TimeoutError):
	"""The request or the stream read exceeded its timeout — retryable."""


class HttpTransportRejected(OSError):
	"""The server refused the stream outright (401/403/404); retrying cannot help."""

	def __init__(self, status_code: int) -> None:
		super().__init__(f"stream rejected with HTTP {status_code}")
		self.status_code = status_code


@dataclass(frozen=True)
class AsyncHttpResponse:
	"""One buffered response: status, headers and body."""

	status_code: int
	headers: Mapping[str, str] = field(default_factory=dict)
	body: bytes = b""

	def text(self, encoding: str = "utf-8") -> str:
		return self.body.decode(encoding, errors="replace")

	def json(self) -> Any:
		return json.loads(self.body.decode("utf-8"))


def _timeout(
	*,
	connect: float,
	read: float | None,
	write: float,
	pool: float,
) -> httpx.Timeout:
	return httpx.Timeout(connect=connect, read=read, write=write, pool=pool)


class AsyncLichessTransport:
	"""Owns one ``httpx.AsyncClient`` per credential identity.

	Public (unauthenticated) requests use a shared client with no credentials, so
	an authenticated token can never leak into a public request. Account switching
	calls :meth:`retire_token`, which cancels nothing but closes the old client
	once its in-flight requests finish.
	"""

	def __init__(
		self,
		*,
		base_url: str = LICHESS_BASE_URL,
		user_agent: str = "ChessBeacon",
		connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
		read_timeout: float | None = DEFAULT_READ_TIMEOUT,
		write_timeout: float = DEFAULT_WRITE_TIMEOUT,
		pool_timeout: float = DEFAULT_POOL_TIMEOUT,
		transport: httpx.AsyncBaseTransport | None = None,
	) -> None:
		if connect_timeout <= 0 or write_timeout <= 0 or pool_timeout <= 0:
			raise ValueError("timeouts must be positive")
		if read_timeout is not None and read_timeout <= 0:
			raise ValueError("read_timeout must be positive or None")
		self._base_url = base_url.rstrip("/")
		self._user_agent = user_agent
		self._connect_timeout = connect_timeout
		self._read_timeout = read_timeout
		self._write_timeout = write_timeout
		self._pool_timeout = pool_timeout
		self._transport_override = transport
		self._clients: dict[str | None, httpx.AsyncClient] = {}
		self._retired: list[httpx.AsyncClient] = []
		self._closed = False

	# -- client identity ------------------------------------------------

	def _client(self, token: str | None) -> httpx.AsyncClient:
		if self._closed:
			raise HttpTransportUnavailable("the Lichess HTTP transport is closed")
		client = self._clients.get(token)
		if client is not None and not client.is_closed:
			return client
		headers = {
			"User-Agent": self._user_agent,
			"Accept-Encoding": "gzip, deflate",
		}
		if token:
			headers["Authorization"] = f"Bearer {token}"
		client = httpx.AsyncClient(
			base_url=self._base_url,
			headers=headers,
			timeout=_timeout(
				connect=self._connect_timeout,
				read=self._read_timeout,
				write=self._write_timeout,
				pool=self._pool_timeout,
			),
			transport=self._transport_override,
			follow_redirects=True,
			# Lichess streams are long-lived: never let HTTPX time out the whole
			# exchange on a client-level deadline, only individual reads.
			limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
		)
		if client is not self._clients.get(token):
			self._clients[token] = client
		return client

	@property
	def open_clients(self) -> int:
		return sum(1 for client in self._clients.values() if not client.is_closed)

	async def retire_token(self, token: str | None) -> None:
		"""Close the client bound to one credential (account switch / sign-out)."""
		client = self._clients.pop(token, None)
		if client is None:
			return
		self._retired.append(client)
		try:
			await client.aclose()
		finally:
			self._retired.remove(client)

	async def aclose(self) -> None:
		"""Close every client. Safe to call twice."""
		self._closed = True
		clients = list(self._clients.values()) + list(self._retired)
		self._clients.clear()
		for client in clients:
			try:
				await client.aclose()
			except Exception:
				log.exception("ChessBeacon transport: closing a Lichess HTTP client failed")

	# -- requests -------------------------------------------------------

	async def request(
		self,
		method: str,
		path: str,
		*,
		token: str | None = None,
		headers: Mapping[str, str] | None = None,
		content: bytes | None = None,
		read_timeout: float | None = None,
	) -> AsyncHttpResponse:
		"""Run one finite request and buffer the body."""
		client = self._client(token)
		request_headers = dict(headers or {})
		try:
			response = await client.request(
				method,
				path,
				headers=request_headers,
				content=content,
				timeout=self._timeout_for(read_timeout),
			)
		except httpx.TimeoutException as error:
			raise HttpTransportTimeout(str(error)) from error
		except httpx.TransportError as error:
			raise HttpTransportUnavailable(str(error)) from error
		return AsyncHttpResponse(response.status_code, dict(response.headers), response.content)

	async def stream_lines(
		self,
		method: str,
		path: str,
		*,
		token: str | None = None,
		headers: Mapping[str, str] | None = None,
		content: bytes | None = None,
		read_timeout: float | None = None,
	) -> AsyncGenerator[str, None]:
		"""Yield decoded lines until the stream ends or the caller cancels.

		Cancelling the consuming task interrupts the socket read and closes the
		response inside this generator's ``async with`` — no other thread touches
		the connection.
		"""
		client = self._client(token)
		request_headers = dict(headers or {})
		try:
			async with client.stream(
				method,
				path,
				headers=request_headers,
				content=content,
				timeout=self._timeout_for(read_timeout),
			) as response:
				self._raise_for_transport_status(response)
				async for line in response.aiter_lines():
					yield line
		except httpx.TimeoutException as error:
			raise HttpTransportTimeout(str(error)) from error
		except httpx.TransportError as error:
			raise HttpTransportUnavailable(str(error)) from error

	async def probe(self, path: str = "/api/user/lichess", *, token: str | None = None) -> AsyncHttpResponse:
		"""One tiny request used by readiness checks."""
		return await self.request("GET", path, token=token)

	def _timeout_for(self, read_timeout: float | None) -> httpx.Timeout:
		read = self._read_timeout if read_timeout is None else read_timeout
		return _timeout(
			connect=self._connect_timeout,
			read=read,
			write=self._write_timeout,
			pool=self._pool_timeout,
		)

	@staticmethod
	def _raise_for_transport_status(response: httpx.Response) -> None:
		"""Fail fast only for statuses that make a stream meaningless.

		Everything else (including 429) is handed to the caller, which owns the
		retry and rate-limit policy.
		"""
		if response.status_code in (401, 403, 404):
			raise HttpTransportRejected(response.status_code)
