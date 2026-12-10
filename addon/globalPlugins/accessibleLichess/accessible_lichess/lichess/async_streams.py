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
from dataclasses import dataclass
from typing import Any

from ..application.runtime import ApplicationRuntime, Submission
from .models import OnlineGameSnapshot
from .online_session import OnlineGameSession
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
	"AsyncOnlineGameStreamService",
]

EVENT_STREAM_PATH = "/api/stream/event"


def _event_stream_path(game_id: str) -> str:
	return f"/api/board/game/stream/{game_id}"


class AsyncEventStream:
	"""An opened NDJSON stream: an async iterator plus its own close."""

	def __init__(self, iterator: AsyncIterator[dict[str, Any]]) -> None:
		self._iterator = iterator

	@property
	def iterator(self) -> AsyncIterator[dict[str, Any]]:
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
			rate_limit_floor=1.0,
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
		self._lock = threading.Lock()
		self._terminal_reason: StreamTerminalReason | None = None
		self._submission: Submission | None = None
		self._closed = False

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
		self._session.close()

	async def _run(self) -> None:
		policy = RetryPolicy(
			max_consecutive_failures=self._max_reconnects,
			base_delay=self._reconnect_delay,
			max_delay=max(30.0, self._reconnect_delay),
			backoff=Backoff.EXPONENTIAL,
			rate_limit_floor=1.0,
		)
		runner = AsyncStreamRunner(
			policy=policy,
			open_stream=self._open_stream,
			consume=self._consume,
			close_stream=lambda stream: stream.aclose(),
			on_opened=self._session.begin_connection,
			on_retrying=lambda _attempt, _delay, _failure: self._session.mark_reconnecting(),
			on_terminal=self._on_terminal,
			sleep=asyncio.sleep,
		)
		await runner.run()

	async def _open_stream(self) -> AsyncEventStream:
		iterator = self._client.iter_ndjson(_event_stream_path(self._game_id)).__aiter__()
		return AsyncEventStream(iterator)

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
