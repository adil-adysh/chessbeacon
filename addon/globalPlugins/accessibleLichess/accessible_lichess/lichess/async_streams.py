"""Coroutine-owned Lichess stream services.

These replace the thread-per-stream services in :mod:`accessible_lichess.lichess.streams`
for the authenticated account-event stream and the per-game board stream. They
keep the observable contract of the thread version — connection-state
transitions, bounded event queues, deduplication, retry classification and
terminal reasons — while the stream itself is a coroutine task on the
application runtime.

Two consequences matter for NVDA:

* Closing a stream is ``task.cancel()`` from the owning service; the coroutine
  that holds the response closes it in its ``finally``. Nothing closes a socket
  from the UI thread, so the historical freeze cannot be reproduced.
* There is no ``join()`` on a reader thread. ``close()`` returns after requesting
  cancellation; teardown waits for the runtime's shared shutdown deadline, not
  for one stream at a time.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from hashlib import sha256
from time import monotonic
from typing import Any
from urllib.parse import quote

from ..application.runtime import ApplicationRuntime, Submission
from .broadcast_stream import (
	BroadcastStreamEvent,
	_terminal_message,
)
from .broadcasts import (
	_BROADCAST_ID,
	BroadcastGame,
	BroadcastPgnFramer,
)
from .models import OnlineGameSnapshot
from .online_session import OnlineGameSession
from .spectator import parse_game_id
from .streaming.lifecycle import (
	AsyncStreamRunner,
	StreamTerminal,
	StreamTerminalReason,
)
from .streaming.retry_policy import Backoff, RetryPolicy, StreamFailure
from .streams import (
	AccountConnectionState,
	AccountEvent,
	AccountEventKind,
	parse_account_event,
)

log = logging.getLogger(__name__)

__all__ = [
	"EVENT_STREAM_PATH",
	"AsyncAccountEventService",
	"AsyncBroadcastRoundStreamService",
	"AsyncOnlineGameStreamService",
	"AsyncSpectatorStreamService",
]

EVENT_STREAM_PATH = "/api/stream/event"

BROADCAST_STREAM_READ_TIMEOUT_SECONDS = 300.0


def _event_stream_path(game_id: str) -> str:
	return f"/api/board/game/stream/{game_id}"


class AsyncEventStream:
	"""An opened NDJSON stream: an async iterator plus its own close."""

	def __init__(self, iterator: AsyncIterator[Any]) -> None:
		self._iterator = iterator

	@property
	def iterator(self) -> AsyncIterator[Any]:
		return self._iterator

	async def aclose(self) -> None:
		aclose = getattr(self._iterator, "aclose", None)
		if aclose is not None:
			await aclose()


@dataclass
class _StreamState:
	state: AccountConnectionState = AccountConnectionState.DISCONNECTED
	terminal_reason: StreamTerminalReason | None = None
	last_failure: StreamFailure | None = None
	consecutive_clean_eofs: int = 0


class AsyncAccountEventService:
	"""Owns the authenticated account-event stream as one runtime task."""

	def __init__(
		self,
		client,
		runtime: ApplicationRuntime,
		*,
		queue_limit: int = 128,
		reconnect_delay: float = 1.0,
		max_reconnects: int | None = None,
		dedupe_limit: int = 512,
		on_publish: Callable[[AccountEvent], None] | None = None,
		on_state_change: Callable[[AccountConnectionState], None] | None = None,
		task_name: str = "ChessBeaconAccountEvents",
		rate_limit_authority: Any = None,
	) -> None:
		if queue_limit < 1 or reconnect_delay < 0 or dedupe_limit < 1:
			raise ValueError("invalid account stream limits")
		if max_reconnects is not None and max_reconnects < 0:
			raise ValueError("max_reconnects cannot be negative")
		self._client = client
		self._runtime = runtime
		self._events: queue.Queue[AccountEvent] = queue.Queue(maxsize=queue_limit)
		self._reconnect_delay = reconnect_delay
		self._max_reconnects = max_reconnects
		self._on_publish = on_publish
		self._on_state_change = on_state_change
		self._task_name = task_name
		self._authority = rate_limit_authority
		self._seen: deque[tuple[AccountEventKind, str, str]] = deque(maxlen=dedupe_limit)
		self._seen_set: set[tuple[AccountEventKind, str, str]] = set()
		self._lock = threading.Lock()
		self._state = _StreamState()
		self._submission: Submission | None = None
		self._closed = False

	# -- public surface (parity with the thread implementation) ----------

	@property
	def state(self) -> AccountConnectionState:
		with self._lock:
			return self._state.state

	@property
	def terminal_reason(self) -> StreamTerminalReason | None:
		with self._lock:
			return self._state.terminal_reason

	@property
	def last_failure_was_clean_eof(self) -> bool:
		with self._lock:
			return self._state.last_failure is StreamFailure.END_OF_STREAM

	@property
	def consecutive_clean_eofs(self) -> int:
		with self._lock:
			return self._state.consecutive_clean_eofs

	def start(self) -> None:
		with self._lock:
			if self._submission is not None or self._closed:
				return
		self._set_state(AccountConnectionState.CONNECTING)
		submission = self._runtime.submit(
			self._run,
			name=self._task_name,
			owner="lichess.async_streams",
		)
		with self._lock:
			self._submission = submission

	def get_event(self, timeout: float | None = None) -> AccountEvent | None:
		if timeout is not None and timeout < 0:
			raise ValueError("timeout cannot be negative")
		try:
			return self._events.get(timeout=timeout)
		except queue.Empty:
			return None

	def close(self) -> None:
		"""Request cancellation; never waits for the stream to finish."""
		with self._lock:
			if self._closed:
				return
			self._closed = True
			submission = self._submission
			self._submission = None
			changed = self._set_state_locked(AccountConnectionState.CLOSED)
		if changed:
			self._notify_state_change(AccountConnectionState.CLOSED)
		if submission is not None:
			submission.cancel()

	# -- stream loop -----------------------------------------------------

	async def _run(self) -> None:
		policy = RetryPolicy(
			max_consecutive_failures=self._max_reconnects,
			base_delay=self._reconnect_delay,
			max_delay=max(60.0, self._reconnect_delay),
			backoff=Backoff.EXPONENTIAL,
			rate_limit_floor=60.0,
		)
		runner = AsyncStreamRunner(
			policy=policy,
			open_stream=self._open_stream,
			consume=self._consume,
			close_stream=lambda stream: stream.aclose(),
			on_opened=self._on_opened,
			on_retrying=self._on_retrying,
			on_terminal=self._on_terminal,
			sleep=asyncio.sleep,
			rate_limit_authority=self._authority,
			name="account-events",
		)
		# The runner's terminal callback owns the final state: a terminal failure
		# must stay FAILED, and cancellation is reported by close() as CLOSED.
		await runner.run()

	async def _open_stream(self) -> AsyncEventStream:
		iterator = self._client.iter_ndjson(EVENT_STREAM_PATH)
		return AsyncEventStream(iterator.__aiter__())

	async def _consume(self, stream: AsyncEventStream) -> bool:
		async for data in stream.iterator:
			try:
				event = parse_account_event(data)
			except ValueError:
				continue
			if event is not None:
				with self._lock:
					self._state.consecutive_clean_eofs = 0
				self._publish(event)
		return False

	def _on_opened(self) -> None:
		self._set_state(AccountConnectionState.CONNECTED)

	def _on_retrying(self, _attempt: int, _delay: float, failure: StreamFailure) -> None:
		with self._lock:
			self._state.last_failure = failure
			if failure is StreamFailure.END_OF_STREAM:
				self._state.consecutive_clean_eofs += 1
			else:
				self._state.consecutive_clean_eofs = 0
		self._set_state(AccountConnectionState.RECONNECTING)

	def _on_terminal(self, terminal: StreamTerminal) -> None:
		with self._lock:
			self._state.last_failure = terminal.failure
			if terminal.failure is StreamFailure.END_OF_STREAM:
				self._state.consecutive_clean_eofs += 1
			else:
				self._state.consecutive_clean_eofs = 0
			self._state.terminal_reason = terminal.reason
		self._set_state(AccountConnectionState.FAILED)

	# -- state and publication -------------------------------------------

	def _set_state(self, state: AccountConnectionState) -> None:
		with self._lock:
			# CLOSED is final: a task that was already inside ``_open_stream`` when
			# close() ran must not publish CONNECTED afterwards.
			if self._closed and state is not AccountConnectionState.CLOSED:
				return
			changed = self._set_state_locked(state)
		if changed:
			self._notify_state_change(state)

	def _set_state_locked(self, state: AccountConnectionState) -> bool:
		if self._state.state is state:
			return False
		self._state.state = state
		return True

	def _notify_state_change(self, state: AccountConnectionState) -> None:
		if self._on_state_change is None:
			return
		try:
			self._on_state_change(state)
		except Exception:
			log.exception("Account stream state listener failed")

	def _publish(self, event: AccountEvent) -> None:
		key = (event.kind, event.entity_id, event.fingerprint)
		if key in self._seen_set:
			return
		if self._on_publish is not None:
			self._on_publish(event)
		# ``put`` with a short timeout keeps the loop responsive when a consumer
		# stops draining (queue full) without blocking it indefinitely.
		try:
			self._events.put(event, timeout=0.05)
		except queue.Full:
			return
		if len(self._seen) == self._seen.maxlen:
			self._seen_set.discard(self._seen[0])
			self._seen.popleft()
		self._seen.append(key)
		self._seen_set.add(key)


class AsyncOnlineGameStreamService:
	"""Runs one game's board stream as a runtime task and publishes snapshots."""

	def __init__(
		self,
		client,
		session: OnlineGameSession,
		game_id: str,
		runtime: ApplicationRuntime,
		*,
		queue_limit: int = 128,
		reconnect_delay: float = 1.0,
		max_reconnects: int | None = None,
		task_name: str = "ChessBeaconGameStream",
		rate_limit_authority: Any = None,
	) -> None:
		if not game_id or queue_limit < 1 or reconnect_delay < 0:
			raise ValueError("invalid game stream settings")
		if max_reconnects is not None and max_reconnects < 0:
			raise ValueError("max_reconnects cannot be negative")
		self._client = client
		self._session = session
		self._game_id = game_id
		self._runtime = runtime
		self._snapshots: queue.Queue[OnlineGameSnapshot] = queue.Queue(maxsize=queue_limit)
		self._reconnect_delay = reconnect_delay
		self._max_reconnects = max_reconnects
		self._task_name = task_name
		self._authority = rate_limit_authority
		self._lock = threading.Lock()
		self._terminal_reason: StreamTerminalReason | None = None
		self._submission: Submission | None = None
		self._closed = False
		self._session_closed = False

	@property
	def terminal_reason(self) -> StreamTerminalReason | None:
		with self._lock:
			return self._terminal_reason

	def start(self) -> None:
		with self._lock:
			if self._submission is not None or self._closed:
				return
		submission = self._runtime.submit(
			self._run,
			name=self._task_name,
			owner="lichess.async_streams",
		)
		with self._lock:
			self._submission = submission

	def get_snapshot(self, timeout: float | None = None) -> OnlineGameSnapshot | None:
		if timeout is not None and timeout < 0:
			raise ValueError("timeout cannot be negative")
		try:
			return self._snapshots.get(timeout=timeout)
		except queue.Empty:
			return None

	def publish_recovered_snapshot(self, snapshot: OnlineGameSnapshot) -> bool:
		"""Queue a validated terminal recovery from the completed-game export."""
		if snapshot.game_id != self._game_id:
			raise ValueError("Recovered snapshot belongs to a different game")
		with self._lock:
			if self._closed:
				return False
		while True:
			try:
				self._snapshots.put_nowait(snapshot)
				return True
			except queue.Full:
				try:
					self._snapshots.get_nowait()
				except queue.Empty:
					continue

	def stop(self, *, preserve_session: bool = False) -> None:
		"""Request cancellation; optionally retain the session for a retry."""
		with self._lock:
			if not self._closed:
				self._closed = True
				submission = self._submission
				self._submission = None
			else:
				submission = None
			close_session = not preserve_session and not self._session_closed
			if close_session:
				self._session_closed = True
		if submission is not None:
			submission.cancel()
		if close_session:
			self._session.close()

	def close(self) -> None:
		"""Cancel the task and retire its session without joining the UI thread."""
		self.stop()

	async def _run(self) -> None:
		policy = RetryPolicy(
			max_consecutive_failures=self._max_reconnects,
			base_delay=self._reconnect_delay,
			max_delay=max(30.0, self._reconnect_delay),
			backoff=Backoff.EXPONENTIAL,
			rate_limit_floor=60.0,
		)
		runner = AsyncStreamRunner(
			policy=policy,
			open_stream=self._open_stream,
			consume=self._consume,
			close_stream=lambda stream: stream.aclose(),
			on_opened=self._on_opened,
			on_retrying=lambda _attempt, _delay, _failure: self._session.mark_reconnecting(),
			on_terminal=self._on_terminal,
			sleep=asyncio.sleep,
			rate_limit_authority=self._authority,
			name=f"game {self._game_id}",
		)
		await runner.run()

	async def _open_stream(self) -> AsyncEventStream:
		iterator = self._client.iter_ndjson(_event_stream_path(self._game_id)).__aiter__()
		return AsyncEventStream(iterator)

	def _on_opened(self) -> None:
		"""Mark the session connection on the loop thread; returns nothing."""
		self._session.begin_connection()

	async def _consume(self, stream: AsyncEventStream) -> bool:
		async for event in stream.iterator:
			if event.get("type") == "gameFull" and event.get("id") != self._game_id:
				raise ValueError("Lichess game stream returned a different game id")
			if self._session.apply_event(event):
				snapshot = self._session.snapshot
				if snapshot is not None:
					self._publish(snapshot)
		return False

	def _on_terminal(self, terminal: StreamTerminal) -> None:
		with self._lock:
			self._terminal_reason = terminal.reason
		self._session.mark_error()

	def _publish(self, snapshot: OnlineGameSnapshot) -> None:
		try:
			self._snapshots.put(snapshot, timeout=0.05)
		except queue.Full:
			return


class AsyncBroadcastRoundStreamService:
	"""Owns one authenticated broadcast round PGN stream as a runtime task.

	Public surface matches ``lichess.broadcast_stream.BroadcastRoundStreamService``
	so ``BroadcastRoundSession`` can consume either implementation: ``start()``,
	``close(join_timeout=...)``, ``drain_events()``, ``connected``, ``finished``
	and ``terminal_reason``. Closing cancels the task and returns immediately.
	"""

	def __init__(
		self,
		client,
		round_id: str,
		runtime: ApplicationRuntime,
		*,
		queue_capacity: int = 2048,
		max_reconnect_attempts: int | None = None,
		retry_delay_seconds: float = 1.0,
		max_retry_delay_seconds: float = 8.0,
		read_timeout_seconds: float = BROADCAST_STREAM_READ_TIMEOUT_SECONDS,
		rate_limit_authority: Any = None,
	) -> None:
		if not isinstance(round_id, str) or not _BROADCAST_ID.fullmatch(round_id):
			raise ValueError("Lichess broadcast round id is invalid")
		if queue_capacity <= 0:
			raise ValueError("queue_capacity must be greater than zero")
		if max_reconnect_attempts is not None and max_reconnect_attempts < 0:
			raise ValueError("max_reconnect_attempts cannot be negative")
		if retry_delay_seconds < 0 or max_retry_delay_seconds < 0:
			raise ValueError("retry delays cannot be negative")
		if read_timeout_seconds <= 0:
			raise ValueError("read_timeout_seconds must be greater than zero")
		self._client = client
		self._runtime = runtime
		self._authority = rate_limit_authority
		self.round_id = round_id
		self._queue: queue.Queue[BroadcastStreamEvent] = queue.Queue(queue_capacity)
		self._lock = threading.Lock()
		self._submission: Submission | None = None
		self._closed = False
		self._finished = threading.Event()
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
			if self._submission is not None:
				raise RuntimeError("Broadcast round stream has already started")
			if self._closed:
				raise RuntimeError("Broadcast round stream is closed")
		submission = self._runtime.submit(
			self._run,
			name=f"ChessBeaconBroadcast-{self.round_id}",
			owner="lichess.async_streams",
		)
		with self._lock:
			self._submission = submission

	def drain_events(self, limit: int = 256) -> tuple[BroadcastStreamEvent, ...]:
		if limit <= 0:
			raise ValueError("limit must be greater than zero")
		events: list[BroadcastStreamEvent] = []
		for _ in range(limit):
			try:
				events.append(self._queue.get_nowait())
			except queue.Empty:
				break
		return tuple(events)

	def close(self, join_timeout: float = 0.0) -> None:
		"""Request cancellation. ``join_timeout`` is accepted for parity and ignored."""
		if join_timeout < 0:
			raise ValueError("join_timeout cannot be negative")
		with self._lock:
			if self._closed:
				return
			self._closed = True
			submission = self._submission
			self._submission = None
		if submission is not None:
			submission.cancel()

	async def _run(self) -> None:
		name = f"broadcast-round {self.round_id}"
		policy = RetryPolicy(
			max_consecutive_failures=self._max_reconnect_attempts,
			base_delay=self._retry_delay_seconds,
			max_delay=self._max_retry_delay_seconds,
			backoff=Backoff.EXPONENTIAL,
			rate_limit_floor=60.0,
		)
		runner = AsyncStreamRunner(
			policy=policy,
			open_stream=self._open_stream,
			consume=self._consume,
			close_stream=lambda stream: stream.aclose(),
			on_opened=self._on_opened,
			on_retrying=self._on_retrying,
			on_terminal=self._on_terminal,
			sleep=asyncio.sleep,
			rate_limit_authority=self._authority,
			name=name,
		)
		try:
			await runner.run()
		finally:
			self._finished.set()

	async def _open_stream(self) -> AsyncEventStream:
		path = f"/api/stream/broadcast/round/{quote(self.round_id, safe='')}.pgn"
		iterator = self._client.stream_text_lines(
			path,
			accept="application/x-chess-pgn",
			read_timeout=self._read_timeout_seconds,
		).__aiter__()
		return AsyncEventStream(iterator)

	async def _consume(self, stream: AsyncEventStream) -> bool:
		framer = BroadcastPgnFramer(strict=False)
		games: dict[str, str] = {}
		async for line in stream.iterator:
			for game in framer.feed(line):
				if not self._publish_game(game):
					return True
				games[game.game_id] = game.result
		for game in framer.close():
			if not self._publish_game(game):
				return True
			games[game.game_id] = game.result
		if not games and framer.skipped:
			# Nothing in this response could be parsed: retrying the same request
			# would repeat the failure forever, so treat it as a protocol error and
			# let the runner stop with a reason the user can retry from.
			raise ValueError("Lichess broadcast round PGN response contained no parseable game")
		if games and all(result != "*" for result in games.values()):
			self._publish(BroadcastStreamEvent("complete"))
			return True
		# Lichess can close a round response without marking it complete: reconnect
		# while games are unfinished or the stream was empty.
		return False

	def _on_opened(self) -> None:
		with self._lock:
			self._connected = True
			reconnected = self._reconnected_pending
			self._reconnected_pending = False
		if reconnected:
			self._publish(BroadcastStreamEvent("reconnected", message="Reconnected to broadcast stream."))

	def _on_retrying(self, attempt: int, _delay: float, _failure) -> None:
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

	def _on_terminal(self, terminal: StreamTerminal) -> None:
		with self._lock:
			self._connected = False
			self._terminal_reason = terminal.reason
		self._publish(BroadcastStreamEvent("error", message=_terminal_message(terminal)))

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
			while True:
				try:
					self._queue.get_nowait()
				except queue.Empty:
					break
			self._queue.put_nowait(
				BroadcastStreamEvent(
					"error",
					message="Broadcast updates exceeded the local queue capacity; reopen the round.",
				)
			)
			return False


class AsyncSpectatorStreamService:
	"""Owns one public spectator stream as a runtime task.

	Public surface matches ``lichess.spectator_stream.SpectatorStreamService``:
	``start``, ``close``, ``get_snapshot``, ``wait``, ``terminal_reason``, plus
	the `session` it publishes into. Closing cancels the task and returns.
	"""

	def __init__(
		self,
		client,
		session,
		game_id: str,
		runtime: ApplicationRuntime,
		*,
		queue_limit: int = 64,
		reconnect_delay: float = 1.0,
		max_reconnects: int | None = None,
		task_name: str = "ChessBeaconSpectatorStream",
		rate_limit_authority: Any = None,
	) -> None:
		if queue_limit < 1 or reconnect_delay < 0:
			raise ValueError("invalid spectator stream settings")
		if max_reconnects is not None and max_reconnects < 0:
			raise ValueError("max_reconnects cannot be negative")
		self._client = client
		self.session = session
		self._game_id = parse_game_id(game_id)
		self._runtime = runtime
		self._authority = rate_limit_authority
		self._queue: queue.Queue[Any] = queue.Queue(maxsize=queue_limit)
		self._reconnect_delay = reconnect_delay
		self._max_reconnects = max_reconnects
		self._task_name = task_name
		self._lock = threading.Lock()
		self._terminal_reason: StreamTerminalReason | None = None
		self._submission: Submission | None = None
		self._closed = False
		self._done = threading.Event()

	@property
	def terminal_reason(self) -> StreamTerminalReason | None:
		with self._lock:
			return self._terminal_reason

	def start(self) -> None:
		with self._lock:
			if self._submission is not None or self._closed:
				return
			self.session.mark_connecting()
		submission = self._runtime.submit(
			self._run,
			name=self._task_name,
			owner="lichess.async_streams",
		)
		with self._lock:
			self._submission = submission

	def get_snapshot(self, timeout: float | None = None):
		try:
			return self._queue.get(timeout=timeout)
		except queue.Empty:
			return None

	def wait(self, timeout: float | None = None) -> bool:
		return self._done.wait(timeout)

	def close(self) -> None:
		"""Request cancellation and retire the session; never joins a thread."""
		with self._lock:
			if self._closed:
				return
			self._closed = True
			submission = self._submission
			self._submission = None
		if submission is not None:
			submission.cancel()
		self.session.close()

	async def _run(self) -> None:
		name = f"spectator {self._game_id}"
		policy = RetryPolicy(
			max_consecutive_failures=self._max_reconnects,
			base_delay=self._reconnect_delay,
			max_delay=max(30.0, self._reconnect_delay),
			backoff=Backoff.EXPONENTIAL,
			rate_limit_floor=60.0,
		)
		runner = AsyncStreamRunner(
			policy=policy,
			open_stream=self._open_stream,
			consume=self._consume,
			close_stream=lambda stream: stream.aclose(),
			on_opened=self.session.mark_connected,
			on_retrying=lambda _attempt, _delay, _failure: self.session.mark_reconnecting(),
			on_terminal=self._on_terminal,
			sleep=asyncio.sleep,
			rate_limit_authority=self._authority,
			name=name,
		)
		try:
			await runner.run()
		finally:
			self._done.set()

	async def _open_stream(self) -> AsyncEventStream:
		iterator = self._client.iter_ndjson(f"/api/stream/game/{self._game_id}").__aiter__()
		return AsyncEventStream(iterator)

	async def _consume(self, stream: AsyncEventStream) -> bool:
		async for event in stream.iterator:
			if not isinstance(event, dict):
				raise ValueError("Spectator stream event must be an object")
			if self.session.apply_event(event):
				snapshot = self.session.snapshot
				if snapshot is not None:
					self._publish(snapshot)
				if self.session.game_status not in (None, "started", "created"):
					self.session.mark_ended()
					return True
		return False

	def _on_terminal(self, terminal: StreamTerminal) -> None:
		with self._lock:
			self._terminal_reason = terminal.reason
		self.session.mark_failed()

	def _publish(self, snapshot) -> None:
		while True:
			try:
				self._queue.put_nowait(snapshot)
				return
			except queue.Full:
				try:
					self._queue.get_nowait()
				except queue.Empty:
					return
