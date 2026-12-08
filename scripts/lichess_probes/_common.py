"""Shared helpers for bounded, sanitized Lichess API diagnostic probes."""

from __future__ import annotations

import http.client
import json
import re
import socket
import ssl
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPHandler, HTTPSHandler, Request, build_opener

REPO_ROOT = Path(__file__).resolve().parents[2]
ADDON_PATH = REPO_ROOT / "addon" / "globalPlugins" / "accessibleLichess"
if str(ADDON_PATH) not in sys.path:
	sys.path.insert(0, str(ADDON_PATH))

from accessible_lichess.lichess.client import BASE_URL, USER_AGENT
from accessible_lichess.lichess.credentials import WindowsCredentialStore

_SENSITIVE_HEADERS = frozenset({"authorization", "cookie", "set-cookie", "x-oauth-token"})
_TOKEN_RE = re.compile(r"\blip_[A-Za-z0-9]{10,}\b")


def load_optional_token() -> str | None:
	"""Load the stored Lichess OAuth token if running on Windows with saved credentials."""
	try:
		return WindowsCredentialStore().load()
	except Exception:  # noqa: BLE001 - probe can run where the Windows credential store is unavailable
		return None


def sanitize_text(text: str) -> str:
	"""Remove any Bearer or Lichess personal token patterns from captured text."""
	text = _TOKEN_RE.sub("lip_REDACTED", text)
	text = re.sub(r"(Bearer\s+)[A-Za-z0-9._-]+", r"\1REDACTED", text, flags=re.IGNORECASE)
	return text


def sanitize_headers(headers: dict[str, str] | Any) -> dict[str, str]:
	"""Return a JSON-serializable, credential-free header dict."""
	clean: dict[str, str] = {}
	if headers is None:
		return clean
	items = headers.items() if hasattr(headers, "items") else []
	for key, value in items:
		k = str(key)
		if k.casefold() in _SENSITIVE_HEADERS:
			clean[k] = "REDACTED"
		else:
			clean[k] = sanitize_text(str(value))
	return clean


@dataclass
class RawProbeCapture:
	url: str
	status_code: int
	headers: dict[str, str]
	started_at: float
	headers_at: float
	ended_at: float | None = None
	chunks: list[dict[str, Any]] = field(default_factory=list)
	lines: list[dict[str, Any]] = field(default_factory=list)
	error: str | None = None
	eof_reached: bool = False
	cancelled: bool = False

	def to_dict(self) -> dict[str, Any]:
		return {
			"url": self.url,
			"status_code": self.status_code,
			"headers": self.headers,
			"headers_latency_ms": round((self.headers_at - self.started_at) * 1000, 2),
			"duration_ms": round(((self.ended_at or time.monotonic()) - self.started_at) * 1000, 2),
			"eof_reached": self.eof_reached,
			"cancelled": self.cancelled,
			"error": self.error,
			"line_count": len(self.lines),
			"lines": self.lines,
			"chunk_count": len(self.chunks),
			"chunks": self.chunks,
		}


def _make_streaming_connection(
	base_cls: type[http.client.HTTPConnection],
	read_timeout: float | None,
) -> type[http.client.HTTPConnection]:
	class _ProbeConnection(base_cls):  # type: ignore[valid-type, misc]
		def getresponse(self, *args, **kwargs):
			sock = self.sock
			response = super().getresponse(*args, **kwargs)
			if read_timeout is not None and sock is not None:
				sock.settimeout(read_timeout)
			return response

	return _ProbeConnection


def open_raw_stream(
	path: str,
	*,
	token: str | None = None,
	accept: str = "application/x-ndjson",
	connect_timeout: float = 10.0,
	read_timeout: float | None = 15.0,
):
	"""Open a raw urllib response with separate connect/read timeouts. Caller owns close()."""
	url = BASE_URL + path
	headers = {"Accept": accept, "User-Agent": USER_AGENT}
	if token:
		headers["Authorization"] = f"Bearer {token.strip()}"

	class _HTTP(HTTPHandler):
		def http_open(self, req: Request):
			return self.do_open(_make_streaming_connection(http.client.HTTPConnection, read_timeout), req)

	class _HTTPS(HTTPSHandler):
		def https_open(self, req: Request):
			return self.do_open(
				_make_streaming_connection(http.client.HTTPSConnection, read_timeout),
				req,
				context=self._context,
			)

	opener = build_opener(_HTTP(), _HTTPS())
	req = Request(url, headers=headers, method="GET")
	try:
		resp = opener.open(req, timeout=connect_timeout)
		return url, resp.status, sanitize_headers(resp.headers), resp
	except HTTPError as err:
		body = b""
		try:
			body = err.read()
		except Exception:  # noqa: BLE001, S110 - preserve HTTP error details when the body is unreadable
			pass
		hdrs = sanitize_headers(err.headers)
		code = err.code
		err.close()
		return url, code, hdrs, body
	except (TimeoutError, URLError) as err:
		if isinstance(err, URLError) and not isinstance(err.reason, (TimeoutError, socket.timeout)):
			raise
		raise TimeoutError(str(err)) from err


def capture_raw_lines(
	path: str,
	*,
	token: str | None = None,
	accept: str = "application/x-ndjson",
	connect_timeout: float = 10.0,
	read_timeout: float = 10.0,
	max_duration: float = 12.0,
	max_lines: int = 100,
	cancel_event: threading.Event | None = None,
	stop_when: Callable[[list[dict[str, Any]]], bool] | None = None,
) -> RawProbeCapture:
	"""Capture raw streaming lines with timestamps, bounding duration and line count."""
	cancel = cancel_event or threading.Event()
	started = time.monotonic()
	url, status, headers, resp_or_body = open_raw_stream(
		path,
		token=token,
		accept=accept,
		connect_timeout=connect_timeout,
		read_timeout=read_timeout,
	)
	headers_at = time.monotonic()
	capture = RawProbeCapture(
		url=url,
		status_code=status,
		headers=headers,
		started_at=started,
		headers_at=headers_at,
	)
	if isinstance(resp_or_body, bytes):
		text = sanitize_text(resp_or_body.decode("utf-8", errors="replace"))
		if text:
			capture.lines.append({"t_ms": round((headers_at - started) * 1000, 2), "raw": text})
		capture.ended_at = time.monotonic()
		return capture

	resp = resp_or_body
	raw_fp = getattr(resp, "fp", None)

	def _close_watchdog() -> None:
		deadline = started + max_duration
		while not cancel.is_set() and time.monotonic() < deadline:
			if cancel.wait(0.1):
				break
		try:
			resp.close()
		except Exception:  # noqa: BLE001, S110 - watchdog close is best effort
			pass

	watchdog = threading.Thread(target=_close_watchdog, daemon=True)
	watchdog.start()
	try:
		while not cancel.is_set() and len(capture.lines) < max_lines:
			if time.monotonic() - started >= max_duration:
				capture.cancelled = True
				break
			try:
				# Use readline() directly so we observe empty keepalive lines immediately
				# without Python's buffered iterator holding onto lines.
				raw_line = resp.readline()
			except (TimeoutError, ssl.SSLError, OSError) as err:
				capture.error = f"{type(err).__name__}: {sanitize_text(str(err))}"
				break
			except (AttributeError, ValueError) as err:
				if cancel.is_set():
					capture.cancelled = True
					break
				capture.error = f"{type(err).__name__}: {sanitize_text(str(err))}"
				break
			now = time.monotonic()
			if not raw_line:
				capture.eof_reached = True
				break
			decoded = sanitize_text(raw_line.decode("utf-8", errors="replace"))
			capture.lines.append(
				{
					"t_ms": round((now - started) * 1000, 2),
					"byte_len": len(raw_line),
					"empty": decoded.strip() == "",
					"raw": decoded,
				}
			)
			if stop_when is not None and stop_when(capture.lines):
				capture.cancelled = True
				break
	finally:
		cancel.set()
		try:
			resp.close()
		except Exception:  # noqa: BLE001, S110 - cleanup close is best effort
			pass
		if raw_fp is not None:
			try:
				raw_fp.close()
			except Exception:  # noqa: BLE001, S110 - cleanup close is best effort
				pass
		capture.ended_at = time.monotonic()
	return capture


def fetch_json(path: str, *, token: str | None = None, timeout: float = 10.0) -> tuple[int, dict[str, str], Any]:
	_url, status, headers, resp_or_body = open_raw_stream(
		path,
		token=token,
		accept="application/json",
		connect_timeout=timeout,
		read_timeout=timeout,
	)
	if isinstance(resp_or_body, bytes):
		text = resp_or_body.decode("utf-8", errors="replace")
		try:
			return status, headers, json.loads(text) if text.strip() else None
		except json.JSONDecodeError:
			return status, headers, sanitize_text(text)
	try:
		body = resp_or_body.read().decode("utf-8", errors="replace")
	finally:
		resp_or_body.close()
	try:
		return status, headers, json.loads(body) if body.strip() else None
	except json.JSONDecodeError:
		return status, headers, sanitize_text(body)


def fetch_text(
	path: str,
	*,
	token: str | None = None,
	accept: str = "application/x-chess-pgn",
	timeout: float = 10.0,
) -> tuple[int, dict[str, str], str]:
	_url, status, headers, resp_or_body = open_raw_stream(
		path,
		token=token,
		accept=accept,
		connect_timeout=timeout,
		read_timeout=timeout,
	)
	if isinstance(resp_or_body, bytes):
		return status, headers, sanitize_text(resp_or_body.decode("utf-8", errors="replace"))
	try:
		body = resp_or_body.read().decode("utf-8", errors="replace")
	finally:
		resp_or_body.close()
	return status, headers, sanitize_text(body)
