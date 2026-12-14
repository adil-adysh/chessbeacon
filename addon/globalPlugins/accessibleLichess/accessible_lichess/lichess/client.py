from __future__ import annotations

import json
import logging
import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from time import monotonic
from typing import Any, Self
from urllib.parse import quote, urlencode

from .streaming.rate_limit import DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, rate_limit_cooldown
from .streaming.retirement import retire
from .transport import (
	HTTPResponse,
	RequestTransport,
	Transport,
	urllib_request_transport,
	urllib_streaming_transport,
	urllib_transport,
)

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

	def get_json(self, path: str) -> Any:
		"""Read a public JSON API response on a worker thread."""
		with self._open_request(path) as response:
			try:
				return json.loads(response.read().decode("utf-8"))
			except TimeoutError as error:
				raise LichessTimeoutError("Lichess response timed out") from error
			except OSError as error:
				raise LichessConnectionError("Could not read Lichess response") from error
			except (UnicodeDecodeError, json.JSONDecodeError) as error:
				raise ValueError("Lichess response contains invalid JSON") from error

	def get_text(self, path: str, *, accept: str = "text/plain") -> str:
		"""Read a public text export from Lichess on a worker thread."""
		with self._open_request(path, accept=accept) as response:
			try:
				return response.read().decode("utf-8")
			except TimeoutError as error:
				raise LichessTimeoutError("Lichess response timed out") from error
			except OSError as error:
				raise LichessConnectionError("Could not read Lichess response") from error
			except UnicodeDecodeError as error:
				raise ValueError("Lichess response contains invalid UTF-8") from error

	def open_stream(self, path: str, *, accept: str = "application/x-ndjson") -> LichessStream:
		"""Open an independent public stream; the returned handle owns its response."""
		if not path.startswith("/") or path.startswith("//"):
			raise ValueError("path must be an absolute Lichess API path")
		if not self._request_lock.acquire(timeout=self._timeout):
			raise LichessTimeoutError("Timed out waiting to open a Lichess stream")
		response: HTTPResponse | None = None
		try:
			response = self._transport(
				BASE_URL + path,
				self._timeout,
				{"Accept": accept, "User-Agent": USER_AGENT},
			)
			if response.status_code >= 400:
				self._raise_http_error(response)
			return LichessStream(response)
		except BaseException:
			if response is not None:
				response.close()
			raise
		finally:
			self._request_lock.release()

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
						except (AttributeError, ValueError, OSError):
							if cancel_event.is_set():
								return
							raise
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


class _OwnedStream:
	"""Cancellation-first ownership of one independently owned HTTP response."""

	def __init__(self, response: HTTPResponse):
		self._response = response
		self._closed = False
		self._reading = False
		self._read_lock = threading.Lock()

	def _begin_read(self) -> bool:
		with self._read_lock:
			if self._closed:
				return False
			self._reading = True
			return True

	def _end_read(self) -> None:
		with self._read_lock:
			self._reading = False

	def close(self) -> None:
		"""Signal cancellation and release the response without blocking the caller."""
		with self._read_lock:
			if self._closed:
				return
			self._closed = True
			reader_inside_call = self._reading
		self._response.interrupt()
		if reader_inside_call:
			# The buffered close waits for the reader's in-flight socket call,
			# which can last until the read timeout. Never do that on the caller.
			retire(self._response.close)
		else:
			self._response.close()

	def __enter__(self) -> Self:
		return self

	def __exit__(self, exc_type, exc_value, traceback) -> None:
		self.close()


class LichessStream(_OwnedStream):
	"""An independently owned NDJSON response; closing it releases only this stream."""

	def iter_events(self, cancel_event: threading.Event | None = None) -> Iterator[dict[str, Any]]:
		lines = iter(self._response.iter_lines())
		while cancel_event is None or not cancel_event.is_set():
			if not self._begin_read():
				return
			try:
				line = next(lines)
			except StopIteration:
				return
			except (AttributeError, ValueError, OSError):
				if self._closed or (cancel_event is not None and cancel_event.is_set()):
					return
				raise
			finally:
				self._end_read()
			if self._closed or (cancel_event is not None and cancel_event.is_set()):
				return
			if not line.strip():
				continue
			try:
				item = json.loads(line.decode("utf-8"))
			except (UnicodeDecodeError, json.JSONDecodeError) as error:
				raise ValueError("Lichess stream contains invalid NDJSON") from error
			if not isinstance(item, dict):
				raise ValueError("Lichess stream event must be a JSON object")
			yield item

	def read_events(self) -> list[dict[str, Any]]:
		return list(self.iter_events())


class LichessTextStream(_OwnedStream):
	"""An independently owned text export response such as a multi-game PGN stream."""

	def iter_lines(self, cancel_event: threading.Event | None = None) -> Iterator[str]:
		lines = iter(self._response.iter_lines())
		while cancel_event is None or not cancel_event.is_set():
			if not self._begin_read():
				return
			try:
				line = next(lines)
			except StopIteration:
				return
			except (AttributeError, ValueError, OSError):
				if self._closed or (cancel_event is not None and cancel_event.is_set()):
					return
				raise
			finally:
				self._end_read()
			if self._closed or (cancel_event is not None and cancel_event.is_set()):
				return
			try:
				yield line.decode("utf-8")
			except UnicodeDecodeError as error:
				raise ValueError("Lichess text stream contains invalid UTF-8") from error


class AuthenticatedLichessClient:
	"""Authenticated synchronous Board API client; call requests from a worker thread."""

	def __init__(
		self,
		token: str,
		*,
		transport: RequestTransport = urllib_request_transport,
		timeout: float = 5.0,
		clock=monotonic,
	):
		if not isinstance(token, str) or not token.strip():
			raise ValueError("token must not be empty")
		if timeout <= 0:
			raise ValueError("timeout must be greater than zero")
		self._token = token.strip()
		self._transport = transport
		self._timeout = timeout
		self._clock = clock
		self._request_lock = threading.Lock()
		self._cooldown_until = 0.0

	@property
	def token(self) -> str:
		"""The access token this client was built for (never logged)."""
		return self._token

	def get_json(self, path: str) -> Any:
		with self._open_request(path, "GET", None, "application/json") as response:
			try:
				return json.loads(response.read().decode("utf-8"))
			except TimeoutError as error:
				raise LichessTimeoutError("Lichess response timed out") from error
			except OSError as error:
				raise LichessConnectionError("Could not read Lichess response") from error
			except (UnicodeDecodeError, json.JSONDecodeError) as error:
				raise ValueError("Lichess response contains invalid JSON") from error

	def get_text(self, path: str, *, accept: str = "text/plain") -> str:
		with self._open_request(path, "GET", None, "application/json", accept=accept) as response:
			try:
				return response.read().decode("utf-8")
			except TimeoutError as error:
				raise LichessTimeoutError("Lichess response timed out") from error
			except OSError as error:
				raise LichessConnectionError("Could not read Lichess response") from error
			except UnicodeDecodeError as error:
				raise ValueError("Lichess response contains invalid UTF-8") from error

	def post_form(self, path: str, values: dict[str, str]) -> bytes:
		body = urlencode(values).encode("utf-8")
		with self._open_request(path, "POST", body, "application/x-www-form-urlencoded") as response:
			try:
				return response.read()
			except TimeoutError as error:
				raise LichessTimeoutError("Lichess response timed out") from error
			except OSError as error:
				raise LichessConnectionError("Could not read Lichess response") from error

	def post_text(self, path: str, value: str, content_type: str = "text/plain") -> bytes:
		with self._open_request(path, "POST", value.encode("utf-8"), content_type) as response:
			return response.read()

	def post(self, path: str) -> bytes:
		with self._open_request(path, "POST", None, "application/json") as response:
			return response.read()

	def delete(self, path: str) -> None:
		with self._open_request(path, "DELETE", None, "application/json"):
			pass

	def open_stream(
		self,
		path: str,
		*,
		method: str = "GET",
		form: dict[str, str] | None = None,
		accept: str = "application/x-ndjson",
		read_timeout: float | None = None,
	) -> LichessStream:
		self._validate_path(path)
		if method not in {"GET", "POST"} or (method == "GET" and form is not None):
			raise ValueError("streams support GET or form-encoded POST requests")
		if read_timeout is not None and read_timeout <= 0:
			raise ValueError("read_timeout must be greater than zero")
		body = urlencode(form).encode("utf-8") if form is not None else None
		content_type = "application/x-www-form-urlencoded" if body is not None else None
		response = self._open_stream_request(path, method, body, accept, content_type, read_timeout=read_timeout)
		return LichessStream(response)

	def open_text_stream(
		self,
		path: str,
		*,
		accept: str = "application/x-chess-pgn",
		read_timeout: float | None = None,
	) -> LichessTextStream:
		self._validate_path(path)
		if read_timeout is not None and read_timeout <= 0:
			raise ValueError("read_timeout must be greater than zero")
		response = self._open_stream_request(
			path,
			"GET",
			None,
			accept,
			None,
			read_timeout=read_timeout,
		)
		return LichessTextStream(response)

	def _open_stream_request(
		self,
		path: str,
		method: str,
		body: bytes | None,
		accept: str,
		content_type: str | None,
		*,
		read_timeout: float | None = None,
	) -> HTTPResponse:
		"""Serialize only stream establishment; the returned response owns a separate connection."""
		if not self._request_lock.acquire(timeout=self._timeout):
			raise LichessTimeoutError("Timed out waiting to open a Lichess stream")
		response: HTTPResponse | None = None
		try:
			self._raise_if_cooling_down()
			try:
				if read_timeout is not None and self._transport is urllib_request_transport:
					response = urllib_streaming_transport(
						BASE_URL + path,
						self._timeout,
						self._headers(accept, content_type),
						method,
						body,
						read_timeout=read_timeout,
					)
				else:
					response = self._transport(
						BASE_URL + path,
						self._timeout,
						self._headers(accept, content_type),
						method,
						body,
					)
			except TimeoutError as error:
				raise LichessTimeoutError("Lichess stream request timed out") from error
			except OSError as error:
				raise LichessConnectionError("Could not connect to Lichess stream") from error
			if response.status_code >= 400:
				self._raise_http_error(response)
			return response
		except BaseException:
			if response is not None:
				response.close()
			raise
		finally:
			self._request_lock.release()

	@contextmanager
	def _open_request(
		self, path: str, method: str, body: bytes | None, content_type: str, *, accept: str = "application/json"
	) -> Iterator[HTTPResponse]:
		self._validate_path(path)
		if not self._request_lock.acquire(timeout=self._timeout):
			raise LichessTimeoutError("Timed out waiting for another Lichess request to finish")
		response: HTTPResponse | None = None
		try:
			self._raise_if_cooling_down()
			try:
				response = self._transport(
					BASE_URL + path,
					self._timeout,
					self._headers(accept, content_type if body is not None else None),
					method,
					body,
				)
			except TimeoutError as error:
				raise LichessTimeoutError("Lichess request timed out") from error
			except OSError as error:
				raise LichessConnectionError("Could not connect to Lichess") from error
			if response.status_code == 429:
				self._raise_http_error(response)
			if response.status_code >= 400:
				LichessClient._raise_http_error(response)
			yield response
		finally:
			try:
				if response is not None:
					response.close()
			finally:
				self._request_lock.release()

	def _headers(self, accept: str, content_type: str | None = None) -> dict[str, str]:
		headers = {"Accept": accept, "Authorization": f"Bearer {self._token}", "User-Agent": USER_AGENT}
		if content_type is not None:
			headers["Content-Type"] = content_type
		return headers

	def _raise_http_error(self, response: HTTPResponse) -> None:
		if response.status_code == 429:
			retry_after = next((v for k, v in response.headers.items() if k.lower() == "retry-after"), None)
			self._cooldown_until = self._clock() + rate_limit_cooldown(retry_after, floor=60.0)
		LichessClient._raise_http_error(response)

	def _raise_if_cooling_down(self) -> None:
		"""Reject requests during a rate-limit cooldown without ever doing unbounded math."""
		remaining = self._cooldown_until - self._clock()
		if not math.isfinite(remaining):
			remaining = DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
			self._cooldown_until = self._clock() + remaining
		if remaining > 0:
			raise LichessRateLimitError(str(max(1, math.ceil(remaining))))

	@staticmethod
	def _validate_path(path: str) -> None:
		if not path.startswith("/") or path.startswith("//"):
			raise ValueError("path must be an absolute Lichess API path")
