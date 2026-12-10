from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, replace
from hashlib import sha256
from time import monotonic
from urllib.parse import quote

from .broadcasts import _BROADCAST_ID, BroadcastGame, BroadcastPgnFramer
from .client import AuthenticatedLichessClient
from .streaming.lifecycle import StreamRunner, StreamTerminal, StreamTerminalReason
from .streaming.retry_policy import Backoff, RetryPolicy, StreamFailure, classify_stream_failure

BROADCAST_STREAM_READ_TIMEOUT_SECONDS = 300.0


@dataclass(frozen=True)
class BroadcastStreamEvent:
	kind: str
	game: BroadcastGame | None = None
	message: str | None = None
	received_at: float | None = None


class BroadcastRoundStreamService:
	"""Own a background reader for one authenticated Lichess broadcast round."""

	def __init__(
		self,
		client: AuthenticatedLichessClient,
		round_id: str,
		*,
		queue_capacity: int = 2048,
		max_reconnect_attempts: int | None = None,
		retry_delay_seconds: float = 1.0,
		max_retry_delay_seconds: float = 8.0,
		read_timeout_seconds: float = BROADCAST_STREAM_READ_TIMEOUT_SECONDS,
	):
		if not isinstance(round_id, str) or not _BROADCAST_ID.fullmatch(round_id):
			raise ValueError("Lichess broadcast round id is invalid")
		if queue_capacity <= 0:
			raise ValueError("queue_capacity must be greater than zero")
		if max_reconnect_attempts is not None and max_reconnect_attempts < 0:
			raise ValueError("max_reconnect_attempts cannot be negative")
		if retry_delay_seconds < 0:
			raise ValueError("retry_delay_seconds cannot be negative")
		if max_retry_delay_seconds < 0:
			raise ValueError("max_retry_delay_seconds cannot be negative")
		if read_timeout_seconds <= 0:
			raise ValueError("read_timeout_seconds must be greater than zero")
		self._client = client
		self.round_id = round_id
		self._queue: queue.Queue[BroadcastStreamEvent] = queue.Queue(queue_capacity)
		self._cancel = threading.Event()
		self._finished = threading.Event()
		self._lock = threading.Lock()
		self._stream = None
		self._thread: threading.Thread | None = None
		self._revisions: dict[str, int] = {}
		self._fingerprints: dict[str, str] = {}
		self._max_reconnect_attempts = max_reconnect_attempts
		self._retry_delay_seconds = retry_delay_seconds
		self._max_retry_delay_seconds = max_retry_delay_seconds
		self._read_timeout_seconds = read_timeout_seconds
		self._terminal_reason: StreamTerminalReason | None = None
		self._reconnected_pending = False
		self._connected = False

	@property
	def finished(self) -> bool:
		return self._finished.is_set()

	@property
	def connected(self) -> bool:
		with self._lock:
			return self._connected

	@property
	def terminal_reason(self) -> StreamTerminalReason | None:
		with self._lock:
			return self._terminal_reason

	def start(self) -> None:
		with self._lock:
			if self._thread is not None:
				raise RuntimeError("Broadcast round stream has already started")
			if self._cancel.is_set():
				raise RuntimeError("Broadcast round stream is closed")
			self._thread = threading.Thread(
				target=self._run,
				name=f"ChessBeaconBroadcast-{self.round_id}",
				daemon=True,
			)
			self._thread.start()

	def drain_events(self, limit: int = 256) -> tuple[BroadcastStreamEvent, ...]:
		if limit <= 0:
			raise ValueError("limit must be greater than zero")
		events = []
		for _ in range(limit):
			try:
				events.append(self._queue.get_nowait())
			except queue.Empty:
				break
		return tuple(events)

	def close(self, join_timeout: float = 1.0) -> None:
		if join_timeout < 0:
			raise ValueError("join_timeout cannot be negative")
		self._cancel.set()
		with self._lock:
			stream = self._stream
			thread = self._thread
		if stream is not None:
			stream.close()
		if thread is not None and thread is not threading.current_thread():
			thread.join(join_timeout)

	def _run(self) -> None:
		path = f"/api/stream/broadcast/round/{quote(self.round_id, safe='')}.pgn"
		policy = RetryPolicy(
			max_consecutive_failures=self._max_reconnect_attempts,
			base_delay=self._retry_delay_seconds,
			max_delay=self._max_retry_delay_seconds,
			backoff=Backoff.EXPONENTIAL,
			rate_limit_floor=60.0,
		)

		def open_stream():
			stream = self._client.open_text_stream(
				path,
				accept="application/x-chess-pgn",
				read_timeout=self._read_timeout_seconds,
			)
			with self._lock:
				self._stream = stream
			return stream

		def close_stream(stream) -> None:
			stream.close()
			with self._lock:
				if self._stream is stream:
					self._stream = None

		def consume(stream) -> bool:
			games: dict[str, str] = {}
			framer = BroadcastPgnFramer(strict=False)
			for line in stream.iter_lines():
				for game in framer.feed(line):
					if self._cancel.is_set():
						return True
					if not self._publish_game(game):
						return True
					games[game.game_id] = game.result
			for game in framer.close():
				if self._cancel.is_set():
					return True
				if not self._publish_game(game):
					return True
				games[game.game_id] = game.result
			if not games and framer.skipped:
				# Nothing in this response could be parsed: retrying the same request
				# would repeat the failure forever, so classify it as a protocol
				# error and stop with a reason the user can retry from.
				raise ValueError("Lichess broadcast round PGN response contained no parseable game")
			if not self._cancel.is_set() and games and all(result != "*" for result in games.values()):
				self._publish(BroadcastStreamEvent("complete"))
				return True
			# Lichess can close a round response without marking it complete.
			# Reconnect on EOF while games are unfinished or the stream was empty.
			return False

		def on_opened() -> None:
			with self._lock:
				self._connected = True
				reconnected = self._reconnected_pending
				self._reconnected_pending = False
			if reconnected:
				self._publish(
					BroadcastStreamEvent("reconnected", message="Reconnected to broadcast stream.")
				)

		def on_retrying(attempt: int, _delay: float, _failure) -> None:
			with self._lock:
				self._connected = False
			self._reconnected_pending = True
			self._publish(
				BroadcastStreamEvent(
					"reconnecting",
					message=(
						f"Reconnecting to broadcast stream (attempt {attempt})..."
						if self._max_reconnect_attempts is None
						else (
							f"Reconnecting to broadcast stream "
							f"(attempt {attempt} of {self._max_reconnect_attempts})..."
						)
					),
				)
			)

		def on_terminal(terminal: StreamTerminal) -> None:
			with self._lock:
				self._connected = False
				self._terminal_reason = terminal.reason
			self._publish(BroadcastStreamEvent("error", message=_terminal_message(terminal)))

		try:
			StreamRunner(
				cancel=self._cancel,
				policy=policy,
				open_stream=open_stream,
				consume=consume,
				close_stream=close_stream,
				on_opened=on_opened,
				on_retrying=on_retrying,
				on_terminal=on_terminal,
				sleep=self._cancel.wait,
				name=f"broadcast-round {self.round_id}",
			).run()
		finally:
			self._finished.set()

	def _publish_game(self, game: BroadcastGame) -> bool:
		fingerprint = sha256(game.pgn.encode("utf-8")).hexdigest()
		if self._fingerprints.get(game.game_id) == fingerprint:
			return True
		self._fingerprints[game.game_id] = fingerprint
		revision = self._revisions.get(game.game_id, 0) + 1
		self._revisions[game.game_id] = revision
		return self._publish(
			BroadcastStreamEvent(
				"game",
				game=replace(game, revision=revision),
				received_at=monotonic(),
			)
		)

	def _publish(self, event: BroadcastStreamEvent) -> bool:
		try:
			self._queue.put_nowait(event)
			return True
		except queue.Full:
			self._cancel.set()
			while True:
				try:
					self._queue.get_nowait()
				except queue.Empty:
					break
			self._queue.put_nowait(
				BroadcastStreamEvent("error", message="Broadcast updates exceeded the local queue capacity; reopen the round.")
			)
			return False


def _terminal_message(terminal: StreamTerminal) -> str:
	if terminal.reason is StreamTerminalReason.AUTHENTICATION:
		return "Authentication failed. Sign in again to follow this broadcast."
	if terminal.reason is StreamTerminalReason.PERMISSION:
		return "This account is not allowed to follow that broadcast round."
	if terminal.reason is StreamTerminalReason.NOT_FOUND:
		return "That broadcast round was not found."
	if terminal.reason is StreamTerminalReason.RETRIES_EXHAUSTED:
		detail = f" {terminal.error}" if terminal.error is not None else ""
		return f"Could not reconnect to the broadcast stream.{detail}"
	if terminal.failure is StreamFailure.PROTOCOL and terminal.error is not None:
		return str(terminal.error)
	return "The broadcast stream failed."


def _retry_delay_seconds(
	error: Exception,
	*,
	attempt: int,
	base_delay: float,
	max_delay: float,
) -> float:
	policy = RetryPolicy(
		base_delay=base_delay,
		max_delay=max_delay,
		backoff=Backoff.EXPONENTIAL,
		rate_limit_floor=1.0,
	)
	return policy.failure_delay(
		classify_stream_failure(error),
		attempt=attempt,
		retry_after=getattr(error, "retry_after", None),
	)
