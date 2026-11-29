from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from .transport import HTTPResponse, Transport, urllib_transport

log = logging.getLogger("nvda.accessible_lichess")
BASE_URL = "https://lichess.org"
USER_AGENT = "AccessibleLichess NVDA add-on (public API client)"


class LichessAPIError(RuntimeError):
	"""Base class for public API failures."""


class LichessTimeoutError(LichessAPIError):
	pass


class LichessConnectionError(LichessAPIError):
	pass


class LichessHTTPError(LichessAPIError):
	def __init__(self, status_code: int):
		self.status_code = status_code
		super().__init__(f"Lichess API returned HTTP {status_code}")


class LichessRateLimitError(LichessHTTPError):
	def __init__(self, retry_after: str | None):
		self.retry_after = retry_after
		LichessAPIError.__init__(self, "Lichess API rate limit reached (HTTP 429)")
		self.status_code = 429


@dataclass(frozen=True)
class PublicUser:
	id: str
	username: str
	title: str | None


class LichessClient:
	"""Synchronous client; call from a worker, never from an NVDA event handler."""

	def __init__(self, transport: Transport = urllib_transport, timeout: float = 5.0):
		if timeout <= 0:
			raise ValueError("timeout must be greater than zero")
		self._transport = transport
		self._timeout = timeout
		self._request_lock = threading.Lock()

	def get_user(self, username: str) -> PublicUser:
		if not username or not username.strip():
			raise ValueError("username must not be empty")
		with self._open_request(f"/api/user/{quote(username.strip(), safe='')}") as response:
			try:
				data: Any = json.loads(response.read().decode("utf-8"))
			except TimeoutError as error:
				raise LichessTimeoutError("Lichess response timed out") from error
			except OSError as error:
				raise LichessConnectionError("Could not read Lichess response") from error
			except (UnicodeDecodeError, json.JSONDecodeError) as error:
				raise ValueError("Lichess response contains invalid JSON") from error
		if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not isinstance(data.get("username"), str):
			raise ValueError("Lichess user response is missing valid id or username fields")
		title = data.get("title")
		if title is not None and not isinstance(title, str):
			raise ValueError("Lichess user response contains an invalid title")
		return PublicUser(data["id"], data["username"], title)

	def iter_ndjson(
		self,
		path: str,
		cancel_event: threading.Event,
		*,
		max_reconnects: int = 0,
		reconnect_delay: float = 1.0,
	) -> Iterator[dict[str, Any]]:
		"""Read NDJSON events, closing streams and optionally reconnecting on transport failure.

		The caller owns event deduplication/resumption because those rules vary by endpoint.
		"""
		if not path.startswith("/") or path.startswith("//"):
			raise ValueError("path must be an absolute Lichess API path")
		if max_reconnects < 0 or reconnect_delay < 0:
			raise ValueError("reconnect settings cannot be negative")
		attempt = 0
		while not cancel_event.is_set():
			try:
				with self._open_request(path, accept="application/x-ndjson") as response:
					lines = iter(response.iter_lines())
					while not cancel_event.is_set():
						try:
							line = next(lines)
						except StopIteration:
							break
						if cancel_event.is_set():
							return
						if not line.strip():
							continue
						item = json.loads(line.decode("utf-8"))
						if not isinstance(item, dict):
							raise ValueError("NDJSON event must be a JSON object")
						yield item
				return
			except (TimeoutError, OSError, LichessTimeoutError, LichessConnectionError) as error:
				if cancel_event.is_set():
					return
				if attempt >= max_reconnects:
					raise LichessTimeoutError("Lichess stream connection failed") from error
				attempt += 1
				if cancel_event.wait(reconnect_delay):
					return

	@contextmanager
	def _open_request(self, path: str, *, accept: str = "application/json") -> Iterator[HTTPResponse]:
		if not self._request_lock.acquire(timeout=self._timeout):
			raise LichessTimeoutError("Timed out waiting for another Lichess request to finish")
		response: HTTPResponse | None = None
		try:
			try:
				response = self._transport(
					BASE_URL + path,
					self._timeout,
					{"Accept": accept, "User-Agent": USER_AGENT},
				)
			except TimeoutError as error:
				log.warning("Lichess request timed out")
				raise LichessTimeoutError("Lichess request timed out") from error
			except OSError as error:
				log.warning("Lichess connection failed")
				raise LichessConnectionError("Could not connect to Lichess") from error
			if response.status_code >= 400:
				self._raise_http_error(response)
			yield response
		finally:
			try:
				if response is not None:
					response.close()
			finally:
				self._request_lock.release()

	@staticmethod
	def _raise_http_error(response: HTTPResponse) -> None:
		if response.status_code == 429:
			retry_after = next((v for k, v in response.headers.items() if k.lower() == "retry-after"), None)
			raise LichessRateLimitError(retry_after)
		raise LichessHTTPError(response.status_code)
