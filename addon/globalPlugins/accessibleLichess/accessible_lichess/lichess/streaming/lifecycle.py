from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from time import monotonic
from typing import Any, Generic, TypeVar

from .retry_policy import (
	TERMINAL_FAILURES,
	ConsecutiveFailureBudget,
	RetryPolicy,
	StreamFailure,
	classify_stream_failure,
)

log = logging.getLogger(__name__)

StreamT = TypeVar("StreamT")


class StreamTerminalReason(str, Enum):
	"""Why a stream worker stopped for good."""

	AUTHENTICATION = "authentication"
	PERMISSION = "permission"
	NOT_FOUND = "not_found"
	PROTOCOL = "protocol"
	RETRIES_EXHAUSTED = "retries_exhausted"
	COMPLETED = "completed"


@dataclass(frozen=True)
class StreamTerminal:
	reason: StreamTerminalReason
	failure: StreamFailure | None = None
	error: BaseException | None = None


_TERMINAL_REASONS = {
	StreamFailure.AUTHENTICATION: StreamTerminalReason.AUTHENTICATION,
	StreamFailure.PERMISSION: StreamTerminalReason.PERMISSION,
	StreamFailure.NOT_FOUND: StreamTerminalReason.NOT_FOUND,
	StreamFailure.PROTOCOL: StreamTerminalReason.PROTOCOL,
}


class StreamRunner(Generic[StreamT]):
	"""Own open/consume/classify/retry/cleanup for one Lichess stream worker.

	The caller keeps all endpoint-specific parsing and publication. `consume`
	returns True when the source itself finished (for example a completed
	broadcast round) and no reconnection should be attempted.
	"""

	def __init__(
		self,
		*,
		cancel: threading.Event,
		policy: RetryPolicy,
		open_stream: Callable[[], StreamT],
		consume: Callable[[StreamT], bool],
		close_stream: Callable[[StreamT], None],
		on_opened: Callable[[], None],
		on_retrying: Callable[[int, float, StreamFailure], None],
		on_terminal: Callable[[StreamTerminal], None],
		sleep: Callable[[float], bool],
		clock: Callable[[], float] = monotonic,
		name: str = "stream",
	):
		self._cancel = cancel
		self._policy = policy
		self._open_stream = open_stream
		self._consume = consume
		self._close_stream = close_stream
		self._on_opened = on_opened
		self._on_retrying = on_retrying
		self._on_terminal = on_terminal
		self._sleep = sleep
		self._clock = clock
		self._name = name

	def run(self) -> None:
		budget = ConsecutiveFailureBudget()
		while not self._cancel.is_set():
			stream: StreamT | None = None
			opened_at: float | None = None
			failure = StreamFailure.END_OF_STREAM
			error: BaseException | None = None
			try:
				stream = self._open_stream()
				if self._cancel.is_set():
					return
				opened_at = self._clock()
				self._on_opened()
				completed = self._consume(stream)
				if self._cancel.is_set():
					return
				if completed:
					return
			except Exception as stream_error:  # noqa: BLE001 - classified below
				if self._cancel.is_set():
					return
				error = stream_error
				failure = classify_stream_failure(stream_error)
				if failure in TERMINAL_FAILURES:
					self._stop(StreamTerminal(_TERMINAL_REASONS[failure], failure, stream_error))
					return
				if opened_at is not None and self._clock() - opened_at >= self._policy.healthy_connection_seconds:
					budget.record_success()
			else:
				if opened_at is not None and self._clock() - opened_at >= self._policy.healthy_connection_seconds:
					budget.record_success()
			finally:
				if stream is not None:
					try:
						self._close_stream(stream)
					except Exception:  # noqa: BLE001 - cleanup must not replace the stream outcome
						log.warning("Stream cleanup failed")
			if self._cancel.is_set():
				return
			attempt = budget.record_failure()
			if budget.exhausted(self._policy):
				self._stop(StreamTerminal(StreamTerminalReason.RETRIES_EXHAUSTED, failure, error))
				return
			delay = self._policy.failure_delay(
				failure,
				attempt=attempt,
				retry_after=getattr(error, "retry_after", None),
			)
			self._retry(attempt, delay, failure)
			if self._sleep(delay):
				return

	def _retry(self, attempt: int, delay: float, failure: StreamFailure) -> None:
		"""Report one retry attempt, then let the service react to it."""
		log.info(
			"Stream %s: %s failure, retrying (attempt %d, delay %.2fs)",
			self._name,
			failure.value,
			attempt,
			delay,
		)
		self._on_retrying(attempt, delay, failure)

	def _stop(self, terminal: StreamTerminal) -> None:
		"""Report why the stream stopped for good, then let the service react."""
		log.warning(
			"Stream %s stopped: reason=%s failure=%s",
			self._name,
			terminal.reason.value,
			terminal.failure.value if terminal.failure is not None else None,
		)
		self._on_terminal(terminal)


class AsyncStreamRunner(Generic[StreamT]):
	"""Coroutine equivalent of :class:`StreamRunner`.

	Same classification, healthy-connection credit, failure budget and terminal
	reporting; the stream is opened, consumed and closed by coroutines running on
	the application runtime, and retry delays are ``await asyncio.sleep`` so a
	shutdown or activity close cancels the wait immediately.

	Cancellation is deletion: ``task.cancel()`` raises ``CancelledError`` inside
	``consume``, the ``finally`` block awaits ``close_stream`` for the resource it
	opened, and the exception propagates. The runner never swallows cancellation.
	"""

	def __init__(
		self,
		*,
		policy: RetryPolicy,
		open_stream: Callable[[], Awaitable[StreamT]],
		consume: Callable[[StreamT], Awaitable[bool]],
		close_stream: Callable[[StreamT], Awaitable[None]],
		on_opened: Callable[[], None],
		on_retrying: Callable[[int, float, StreamFailure], None],
		on_terminal: Callable[[StreamTerminal], None],
		sleep: Callable[[float], Awaitable[None]],
		clock: Callable[[], float] = monotonic,
		rate_limit_authority: Any = None,
		name: str = "stream",
	):
		self._policy = policy
		self._open_stream = open_stream
		self._consume = consume
		self._close_stream = close_stream
		self._on_opened = on_opened
		self._on_retrying = on_retrying
		self._on_terminal = on_terminal
		self._sleep = sleep
		self._clock = clock
		self._authority = rate_limit_authority
		self._name = name

	async def run(self) -> None:
		budget = ConsecutiveFailureBudget()
		while True:
			if self._authority is not None:
				cooldown = float(self._authority.cooldown_remaining_seconds())
				if cooldown > 0:
					await self._sleep(cooldown)
			stream: StreamT | None = None
			opened_at: float | None = None
			failure = StreamFailure.END_OF_STREAM
			error: BaseException | None = None
			try:
				stream = await self._open_stream()
				opened_at = self._clock()
				self._on_opened()
				completed = await self._consume(stream)
				if completed:
					return
			except asyncio.CancelledError:
				raise
			except Exception as stream_error:  # noqa: BLE001 - classified below
				error = stream_error
				failure = classify_stream_failure(stream_error)
				if failure in TERMINAL_FAILURES:
					self._stop(StreamTerminal(_TERMINAL_REASONS[failure], failure, stream_error))
					return
				if opened_at is not None and self._clock() - opened_at >= self._policy.healthy_connection_seconds:
					budget.record_success()
			else:
				if opened_at is not None and self._clock() - opened_at >= self._policy.healthy_connection_seconds:
					budget.record_success()
			finally:
				if stream is not None:
					try:
						await self._close_stream(stream)
					except asyncio.CancelledError:
						raise
					except Exception:  # noqa: BLE001 - cleanup must not replace the stream outcome
						log.warning("Stream cleanup failed")
			attempt = budget.record_failure()
			if budget.exhausted(self._policy):
				self._stop(StreamTerminal(StreamTerminalReason.RETRIES_EXHAUSTED, failure, error))
				return
			retry_after = getattr(error, "retry_after", None)
			delay = self._policy.failure_delay(
				failure,
				attempt=attempt,
				retry_after=retry_after,
			)
			if failure is StreamFailure.RATE_LIMIT and self._authority is not None:
				delay = max(delay, float(self._authority.record_rate_limit(retry_after)))
			self._retry(attempt, delay, failure)
			await self._sleep(delay)

	def _retry(self, attempt: int, delay: float, failure: StreamFailure) -> None:
		"""Report one retry attempt, then let the service react to it."""
		log.info(
			"Stream %s: %s failure, retrying (attempt %d, delay %.2fs)",
			self._name,
			failure.value,
			attempt,
			delay,
		)
		self._on_retrying(attempt, delay, failure)

	def _stop(self, terminal: StreamTerminal) -> None:
		"""Report why the stream stopped for good, then let the service react."""
		log.warning(
			"Stream %s stopped: reason=%s failure=%s",
			self._name,
			terminal.reason.value,
			terminal.failure.value if terminal.failure is not None else None,
		)
		self._on_terminal(terminal)
