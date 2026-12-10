from __future__ import annotations

import http.client
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from urllib.error import HTTPError, URLError
from urllib.request import HTTPHandler, HTTPSHandler, Request, build_opener, urlopen


@dataclass
class HTTPResponse:
	status_code: int
	headers: Mapping[str, str] = field(default_factory=dict)
	body: bytes = b""
	stream: object | None = None

	def iter_lines(self):
		if self.stream is not None:
			for line in self.stream:  # type: ignore[union-attr]
				yield line
		else:
			yield from self.body.splitlines()

	def read(self) -> bytes:
		if self.stream is not None:
			return self.stream.read()  # type: ignore[union-attr]
		return self.body

	def close(self) -> None:
		if self.stream is not None:
			self.stream.close()  # type: ignore[union-attr]


Transport = Callable[[str, float, dict[str, str]], HTTPResponse]
RequestTransport = Callable[[str, float, dict[str, str], str, bytes | None], HTTPResponse]


def urllib_transport(url: str, timeout: float, headers: dict[str, str]) -> HTTPResponse:
	return urllib_request_transport(url, timeout, headers, "GET", None)


def urllib_request_transport(
	url: str,
	timeout: float,
	headers: dict[str, str],
	method: str = "GET",
	body: bytes | None = None,
) -> HTTPResponse:
	if method not in {"GET", "POST", "DELETE"}:
		raise ValueError("Only GET, POST, and DELETE requests are supported")
	request = Request(url, data=body, headers=headers, method=method)
	try:
		response = urlopen(request, timeout=timeout)
		return HTTPResponse(response.status, response.headers, stream=response)
	except HTTPError as error:
		try:
			return HTTPResponse(error.code, error.headers, b"")
		finally:
			error.close()
	except (TimeoutError, URLError) as error:
		if isinstance(error, URLError) and not isinstance(error.reason, (TimeoutError, socket.timeout)):
			raise
		raise TimeoutError(str(error)) from error


def _make_streaming_connection(
	base_cls: type[http.client.HTTPConnection],
	read_timeout: float | None,
) -> type[http.client.HTTPConnection]:
	class _StreamingConnection(base_cls):  # type: ignore[valid-type, misc]
		def getresponse(self, *args, **kwargs):
			sock = self.sock
			response = super().getresponse(*args, **kwargs)
			if read_timeout is not None and sock is not None:
				sock.settimeout(read_timeout)
			return response

	return _StreamingConnection


def urllib_streaming_transport(
	url: str,
	connect_timeout: float,
	headers: dict[str, str],
	method: str,
	body: bytes | None,
	*,
	read_timeout: float | None = None,
) -> HTTPResponse:
	"""Open a caller-owned HTTP/HTTPS stream with separate connect and read timeouts.

	Uses urllib.request.build_opener with custom HTTP/HTTPS handlers so standard
	urllib validation, proxy handling, and redirects are preserved while
	applying read_timeout to the underlying socket after response headers are read.
	"""
	if method not in {"GET", "POST", "DELETE"}:
		raise ValueError("Only GET, POST, and DELETE requests are supported")

	class _StreamingHTTPHandler(HTTPHandler):
		def http_open(self, req: Request):
			return self.do_open(
				_make_streaming_connection(http.client.HTTPConnection, read_timeout),
				req,
			)

	class _StreamingHTTPSHandler(HTTPSHandler):
		def https_open(self, req: Request):
			return self.do_open(
				_make_streaming_connection(http.client.HTTPSConnection, read_timeout),
				req,
				context=self._context,
			)

	request = Request(url, data=body, headers=headers, method=method)
	opener = build_opener(_StreamingHTTPHandler(), _StreamingHTTPSHandler())
	try:
		response = opener.open(request, timeout=connect_timeout)
		return HTTPResponse(response.status, response.headers, stream=response)
	except HTTPError as error:
		try:
			return HTTPResponse(error.code, error.headers, b"")
		finally:
			error.close()
	except (TimeoutError, URLError) as error:
		if isinstance(error, URLError) and not isinstance(error.reason, (TimeoutError, socket.timeout)):
			raise
		raise TimeoutError(str(error)) from error
