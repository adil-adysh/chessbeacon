"""Regression tests for the stream retirement contract.

Closing a stream must never wait for a reader that is parked in a socket read.
A quiet live broadcast round can block ``read`` for the full read timeout (the
broadcast PGN timeout is 300 seconds), and the NVDA UI thread runs the close.
Windows does not reliably wake a blocked ``recv``, so the blocking part of the
close must move off the caller's thread.
"""

from __future__ import annotations

import io
import socket
import threading
import time

from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessTextStream
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming.retirement import (
	wait_until_idle,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse


def test_closing_a_text_stream_never_waits_for_a_blocked_reader() -> None:
	reader_socket, peer_socket = socket.socketpair()
	reader = reader_socket.makefile("rb")
	stream = LichessTextStream(HTTPResponse(200, {}, stream=reader))
	seen: list[str] = []

	def consume() -> None:
		try:
			seen.extend(stream.iter_lines(threading.Event()))
		except OSError:
			pass

	reader_thread = threading.Thread(target=consume, daemon=True)
	reader_thread.start()
	time.sleep(0.1)  # Let the reader park inside the socket read.
	assert reader_thread.is_alive()

	try:
		started = time.monotonic()
		stream.close()
		elapsed = time.monotonic() - started
		assert elapsed < 1.0, f"close blocked the caller for {elapsed:.2f}s"
	finally:
		peer_socket.close()

	reader_thread.join(timeout=2.0)
	assert not reader_thread.is_alive(), "the reader should end when the peer closes"
	assert seen == []
	assert wait_until_idle(2.0), "the deferred response close should complete after the reader ends"


def test_closing_an_unread_stream_releases_it_synchronously() -> None:
	class TrackingStream:
		closed = False

		def close(self) -> None:
			self.closed = True

	tracked = TrackingStream()
	stream = LichessTextStream(HTTPResponse(200, {}, stream=tracked))
	stream.close()
	assert tracked.closed is True, "no reader can be blocked, so close must be immediate"


def test_interrupt_ignores_streams_without_a_socket() -> None:
	buffer = io.BytesIO(b"no socket here\n")
	response = HTTPResponse(200, {}, stream=buffer)
	response.interrupt()  # Must be a harmless no-op.
	assert buffer.tell() == 0
	response.close()


def test_interrupt_is_safe_to_call_twice() -> None:
	left, right = socket.socketpair()
	try:
		reader = left.makefile("rb")
		response = HTTPResponse(200, {}, stream=reader)
		response.interrupt()
		response.interrupt()
		response.close()
	finally:
		right.close()
		try:
			left.close()
		except OSError:
			pass
