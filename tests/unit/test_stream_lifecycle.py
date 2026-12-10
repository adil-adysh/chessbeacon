from __future__ import annotations

import logging
import threading

from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import (
	LichessConnectionError,
	LichessHTTPError,
	LichessRateLimitError,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming.lifecycle import (
	StreamRunner,
	StreamTerminalReason,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming.retry_policy import (
	Backoff,
	RetryPolicy,
)


class _Clock:
	def __init__(self) -> None:
		self.now = 0.0

	def __call__(self) -> float:
		return self.now

LIFECYCLE_LOGGER = "globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming.lifecycle"


def _policy(**overrides) -> RetryPolicy:
	values = {
		"max_consecutive_failures": 3,
		"base_delay": 0.0,
		"max_delay": 0.0,
		"backoff": Backoff.FIXED,
		"rate_limit_floor": 1.0,
		"healthy_connection_seconds": 30.0,
	}
	values.update(overrides)
	return RetryPolicy(**values)


def _runner(clock, policy, cancel, open_stream, consume=lambda _stream: False, terminals=None, sleep=lambda _d: False):
	return StreamRunner(
		cancel=cancel,
		policy=policy,
		open_stream=open_stream,
		consume=consume,
		close_stream=lambda _stream: None,
		on_opened=lambda: None,
		on_retrying=lambda _attempt, _delay, _failure: None,
		on_terminal=(terminals.append if terminals is not None else (lambda _terminal: None)),
		sleep=sleep,
		clock=clock,
	)


def test_healthy_connection_resets_the_consecutive_failure_budget() -> None:
	clock = _Clock()
	cancel = threading.Event()
	terminals = []
	opens = 0

	def open_stream():
		nonlocal opens
		opens += 1
		return opens

	def consume(stream):
		if stream == 3:
			# This connection stayed healthy before it failed.
			clock.now += 11.0
			raise OSError("dropped after a healthy connection")
		raise LichessHTTPError(503)

	_runner(
		clock,
		_policy(max_consecutive_failures=2, healthy_connection_seconds=10.0),
		cancel,
		open_stream,
		consume,
		terminals,
	).run()

	assert opens == 5
	assert [terminal.reason for terminal in terminals] == [StreamTerminalReason.RETRIES_EXHAUSTED]


def test_cancel_during_backoff_stops_without_another_attempt() -> None:
	cancel = threading.Event()
	terminals = []
	opens = 0

	def open_stream():
		nonlocal opens
		opens += 1
		raise LichessHTTPError(503)

	def sleep(_delay: float) -> bool:
		cancel.set()
		return True

	_runner(_Clock(), _policy(), cancel, open_stream, terminals=terminals, sleep=sleep).run()

	assert opens == 1
	assert terminals == []


def test_cancel_during_connection_establishment_skips_consumption() -> None:
	cancel = threading.Event()
	consumed = []
	terminals = []

	def open_stream():
		cancel.set()
		return object()

	_runner(
		_Clock(),
		_policy(),
		cancel,
		open_stream,
		lambda stream: consumed.append(stream) or False,
		terminals,
	).run()

	assert consumed == []
	assert terminals == []


def test_authentication_failure_is_terminal_and_not_retried() -> None:
	cancel = threading.Event()
	terminals = []
	opens = 0

	def open_stream():
		nonlocal opens
		opens += 1
		raise LichessHTTPError(401)

	_runner(_Clock(), _policy(), cancel, open_stream, terminals=terminals).run()

	assert opens == 1
	assert terminals[0].reason is StreamTerminalReason.AUTHENTICATION


def test_completed_connection_does_not_reconnect() -> None:
	cancel = threading.Event()
	opens = 0
	terminals = []

	def open_stream():
		nonlocal opens
		opens += 1
		return object()

	_runner(
		_Clock(),
		_policy(),
		cancel,
		open_stream,
		lambda _stream: True,
		terminals,
	).run()

	assert opens == 1
	assert terminals == []


def test_rate_limit_attempt_uses_finite_delay_from_sanitized_retry_after() -> None:
	cancel = threading.Event()
	delays = []

	def open_stream():
		raise LichessRateLimitError("inf")

	def sleep(delay: float) -> bool:
		delays.append(delay)
		cancel.set()
		return True

	runner = StreamRunner(
		cancel=cancel,
		policy=_policy(rate_limit_floor=60.0),
		open_stream=open_stream,
		consume=lambda _stream: False,
		close_stream=lambda _stream: None,
		on_opened=lambda: None,
		on_retrying=lambda _attempt, _delay, _failure: None,
		on_terminal=lambda _terminal: None,
		sleep=sleep,
		clock=_Clock(),
	)
	runner.run()

	assert delays == [60.0]

def test_stream_lifecycle_is_logged_with_the_stream_name(caplog) -> None:
	"""The log must say which stream did what: a silent stop is unactionable."""
	cancel = threading.Event()
	terminals = []

	def open_stream():
		raise LichessHTTPError(401)

	with caplog.at_level(logging.INFO, logger=LIFECYCLE_LOGGER):
		StreamRunner(
			cancel=cancel,
			policy=_policy(),
			open_stream=open_stream,
			consume=lambda _stream: False,
			close_stream=lambda _stream: None,
			on_opened=lambda: None,
			on_retrying=lambda _attempt, _delay, _failure: None,
			on_terminal=terminals.append,
			sleep=lambda _d: False,
			clock=_Clock(),
			name="broadcast-round round001",
		).run()

	messages = [record.getMessage() for record in caplog.records]
	assert any("broadcast-round round001" in message for message in messages)
	stopped = [message for message in messages if "stopped" in message]
	assert stopped and "reason=authentication" in stopped[0]
	assert terminals[0].reason is StreamTerminalReason.AUTHENTICATION


def test_a_retry_is_logged_before_the_backoff(caplog) -> None:
	cancel = threading.Event()
	sleeps = []

	def open_stream():
		raise LichessConnectionError("connection reset")

	with caplog.at_level(logging.INFO, logger=LIFECYCLE_LOGGER):
		StreamRunner(
			cancel=cancel,
			policy=_policy(max_consecutive_failures=1),
			open_stream=open_stream,
			consume=lambda _stream: False,
			close_stream=lambda _stream: None,
			on_opened=lambda: None,
			on_retrying=lambda _attempt, _delay, _failure: None,
			on_terminal=lambda _terminal: None,
			sleep=lambda delay: sleeps.append(delay) or False,
			clock=_Clock(),
			name="game abc12345",
		).run()

	messages = [record.getMessage() for record in caplog.records]
	assert any("game abc12345" in message and "retrying" in message for message in messages)
	assert sleeps, "the runner should have waited before retrying"
