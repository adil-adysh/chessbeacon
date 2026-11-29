from __future__ import annotations

import socket
from dataclasses import dataclass, field
from typing import Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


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


def urllib_transport(url: str, timeout: float, headers: dict[str, str]) -> HTTPResponse:
	request = Request(url, headers=headers, method="GET")
	try:
		response = urlopen(request, timeout=timeout)
		return HTTPResponse(response.status, response.headers, stream=response)
	except HTTPError as error:
		try:
			return HTTPResponse(error.code, error.headers, b"")
		finally:
			error.close()
	except (TimeoutError, socket.timeout, URLError) as error:
		if isinstance(error, URLError) and not isinstance(error.reason, (TimeoutError, socket.timeout)):
			raise
		raise TimeoutError(str(error)) from error
