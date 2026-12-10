"""Asynchronous Lichess clients that run on the application runtime.

These are the coroutine counterparts of :class:`LichessClient` and
:class:`AuthenticatedLichessClient`. They keep the synchronous clients'
semantics — the same exception vocabulary, the same NDJSON framing rules, the
same "caller owns deduplication" contract — while replacing blocking socket
reads and the request lock with task-based ownership.

Why no request lock: the synchronous clients serialise requests because one
``urllib`` opener is not safe for concurrent streaming reads, and a lock held for
the lifetime of a stream is what made shutdown fragile. Here each request is an
independent task on the loop, so concurrency is bounded by the transport's
connection pool (8 connections, 4 keep-alive) instead.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import aclosing
from typing import Any
from urllib.parse import quote, urlencode

from .async_transport import (
	AsyncHttpResponse,
	AsyncLichessTransport,
	HttpTransportRejected,
	HttpTransportTimeout,
	HttpTransportUnavailable,
)
from .client import (
	LichessConnectionError,
	LichessHTTPError,
	LichessRateLimitError,
	LichessTimeoutError,
	PublicUser,
)

log = logging.getLogger(__name__)

__all__ = ["AsyncAuthenticatedLichessClient", "AsyncLichessClient", "parse_ndjson_line"]

USER_AGENT = "ChessBeacon"


def parse_ndjson_line(line: str) -> dict[str, Any] | None:
	"""Parse one NDJSON line, returning None for blank heartbeat lines."""
	if not line.strip():
		return None
	try:
		item: Any = json.loads(line)
	except json.JSONDecodeError as error:
		raise ValueError("Lichess stream contains invalid JSON") from error
	if not isinstance(item, dict):
		raise ValueError("NDJSON event must be a JSON object")
	return item


def _raise_for_status(status_code: int, headers: Mapping[str, str]) -> None:
	if status_code < 400:
		return
	if status_code == 429:
		retry_after = next((value for key, value in headers.items() if key.lower() == "retry-after"), None)
		raise LichessRateLimitError(retry_after)
	raise LichessHTTPError(status_code)


def _validate_path(path: str) -> None:
	if not path.startswith("/") or path.startswith("//"):
		raise ValueError("path must be an absolute Lichess API path")


class AsyncLichessClient:
	"""Public (unauthenticated) Lichess API client; every method is a coroutine."""

	def __init__(self, transport: AsyncLichessTransport, *, timeout: float | None = None) -> None:
		if timeout is not None and timeout <= 0:
			raise ValueError("timeout must be greater than zero")
		self._transport = transport
		self._timeout = timeout

	async def get_user(self, username: str) -> PublicUser:
		if not username or not username.strip():
			raise ValueError("username must not be empty")
		response = await self._request(f"/api/user/{quote(username.strip(), safe='')}", accept="application/json")
		data = self._decode_json(response)
		if (
			not isinstance(data, dict)
			or not isinstance(data.get("id"), str)
			or not isinstance(data.get("username"), str)
		):
			raise ValueError("Lichess user response is missing valid id or username fields")
		title = data.get("title")
		if title is not None and not isinstance(title, str):
			raise ValueError("Lichess user response contains an invalid title")
		return PublicUser(data["id"], data["username"], title)

	async def get_text(self, path: str, *, accept: str = "text/plain") -> str:
		_validate_path(path)
		response = await self._request(path, accept=accept)
		return self._decode_text(response)

	async def iter_ndjson(
		self,
		path: str,
		*,
		accept: str = "application/x-ndjson",
		max_reconnects: int = 0,
		reconnect_delay: float = 1.0,
	) -> AsyncIterator[dict[str, Any]]:
		"""Yield NDJSON events, optionally reconnecting after a transport failure.

		Cancellation is task cancellation: the caller cancels this task and the
		stream's ``async with`` closes the response on the loop.
		"""
		_validate_path(path)
		if max_reconnects < 0 or reconnect_delay < 0:
			raise ValueError("reconnect settings cannot be negative")
		attempt = 0
		while True:
			try:
				# ``aclosing`` closes the transport generator (and therefore the
				# HTTP response) deterministically when this task is cancelled or
				# when iteration stops early; an ``async for`` alone would leave
				# the response to the garbage collector.
				async with aclosing(
					self._transport.stream_lines("GET", path, headers={"Accept": accept})
				) as lines:
					async for line in lines:
						event = parse_ndjson_line(line)
						if event is not None:
							yield event
				return
			except HttpTransportRejected as error:
				# 401/403/404 cannot be fixed by reconnecting; the stream runner
				# classifies LichessHTTPError as a terminal failure.
				raise LichessHTTPError(error.status_code) from error
			except (HttpTransportTimeout, HttpTransportUnavailable) as error:
				if attempt >= max_reconnects:
					raise LichessTimeoutError("Lichess stream connection failed") from error
				attempt += 1
				await asyncio.sleep(reconnect_delay)

	async def _request(self, path: str, *, accept: str) -> AsyncHttpResponse:
		_validate_path(path)
		try:
			response = await self._transport.request(
				"GET",
				path,
				headers={"Accept": accept},
				read_timeout=self._timeout,
			)
		except HttpTransportTimeout as error:
			raise LichessTimeoutError("Lichess request timed out") from error
		except HttpTransportUnavailable as error:
			raise LichessConnectionError("Could not connect to Lichess") from error
		_raise_for_status(response.status_code, response.headers)
		return response

	@staticmethod
	def _decode_text(response: AsyncHttpResponse) -> str:
		try:
			return response.body.decode("utf-8")
		except UnicodeDecodeError as error:
			raise ValueError("Lichess response contains invalid UTF-8") from error

	@staticmethod
	def _decode_json(response: AsyncHttpResponse) -> Any:
		try:
			return json.loads(response.body.decode("utf-8"))
		except UnicodeDecodeError as error:
			raise ValueError("Lichess response contains invalid UTF-8") from error
		except json.JSONDecodeError as error:
			raise ValueError("Lichess response contains invalid JSON") from error


class AsyncAuthenticatedLichessClient:
	"""Authenticated Lichess API client bound to one OAuth token.

	The token is captured at construction, so a sign-out or account switch retires
	this client and its transport-level connection pool together; stale responses
	can only be delivered to callers that still hold the old instance.
	"""

	def __init__(
		self,
		transport: AsyncLichessTransport,
		token: str,
		*,
		timeout: float | None = None,
	) -> None:
		if not token:
			raise ValueError("an authenticated client requires a token")
		if timeout is not None and timeout <= 0:
			raise ValueError("timeout must be greater than zero")
		self._transport = transport
		self._token = token
		self._timeout = timeout

	async def get_json(self, path: str) -> Any:
		response = await self._request("GET", path, accept="application/json")
		return self._decode_json(response)

	async def get_text(self, path: str, *, accept: str = "text/plain") -> str:
		response = await self._request("GET", path, accept=accept)
		return self._decode_text(response)

	async def post_form(self, path: str, values: dict[str, str]) -> bytes:
		body = urlencode(values).encode("ascii")
		response = await self._request(
			"POST",
			path,
			accept="application/json",
			content=body,
			content_type="application/x-www-form-urlencoded",
		)
		return response.body

	async def post_text(self, path: str, value: str, content_type: str = "text/plain") -> bytes:
		response = await self._request(
			"POST",
			path,
			accept="application/json",
			content=value.encode("utf-8"),
			content_type=content_type,
		)
		return response.body

	async def post(self, path: str) -> bytes:
		response = await self._request("POST", path, accept="application/json")
		return response.body

	async def delete(self, path: str) -> None:
		await self._request("DELETE", path, accept="application/json")

	async def iter_ndjson(
		self,
		path: str,
		*,
		accept: str = "application/x-ndjson",
		read_timeout: float | None = None,
		max_reconnects: int = 0,
		reconnect_delay: float = 1.0,
	) -> AsyncIterator[dict[str, Any]]:
		_validate_path(path)
		if max_reconnects < 0 or reconnect_delay < 0:
			raise ValueError("reconnect settings cannot be negative")
		attempt = 0
		while True:
			try:
				async with aclosing(
					self._transport.stream_lines(
						"GET",
						path,
						token=self._token,
						headers={"Accept": accept},
						read_timeout=read_timeout,
					)
				) as lines:
					async for line in lines:
						event = parse_ndjson_line(line)
						if event is not None:
							yield event
				return
			except HttpTransportRejected as error:
				raise LichessHTTPError(error.status_code) from error
			except (HttpTransportTimeout, HttpTransportUnavailable) as error:
				if attempt >= max_reconnects:
					raise LichessTimeoutError("Lichess stream connection failed") from error
				attempt += 1
				await asyncio.sleep(reconnect_delay)

	async def stream_text_lines(
		self,
		path: str,
		*,
		accept: str = "text/plain",
		read_timeout: float | None = None,
	) -> AsyncIterator[str]:
		"""Yield raw non-empty lines (used for PGN streams)."""
		_validate_path(path)
		async with aclosing(
			self._transport.stream_lines(
				"GET",
				path,
				token=self._token,
				headers={"Accept": accept},
				read_timeout=read_timeout,
			)
		) as lines:
			async for line in lines:
				if line:
					yield line

	async def _request(
		self,
		method: str,
		path: str,
		*,
		accept: str,
		content: bytes | None = None,
		content_type: str | None = None,
	) -> AsyncHttpResponse:
		_validate_path(path)
		headers = {"Accept": accept}
		if content_type:
			headers["Content-Type"] = content_type
		try:
			response = await self._transport.request(
				method,
				path,
				token=self._token,
				headers=headers,
				content=content,
				read_timeout=self._timeout,
			)
		except HttpTransportTimeout as error:
			raise LichessTimeoutError("Lichess request timed out") from error
		except HttpTransportUnavailable as error:
			raise LichessConnectionError("Could not connect to Lichess") from error
		_raise_for_status(response.status_code, response.headers)
		return response

	@staticmethod
	def _decode_text(response: AsyncHttpResponse) -> str:
		return AsyncLichessClient._decode_text(response)

	@staticmethod
	def _decode_json(response: AsyncHttpResponse) -> Any:
		return AsyncLichessClient._decode_json(response)
