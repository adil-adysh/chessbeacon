"""Tests for the coroutine-owned Lichess stream services.

The runtime is real (a thread with an owned loop) because that is the boundary
the product uses; the Lichess client is a deterministic fake so reconnect,
terminal and deduplication behaviour can be driven precisely without sleeps.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_streams import (
	AsyncAccountEventService,
	AsyncOnlineGameStreamService,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import (
	LichessHTTPError,
	LichessTimeoutError,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming.lifecycle import (
	StreamTerminalReason,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streams import (
	AccountConnectionState,
	AccountEventKind,
)


class FakeAsyncClient:
	"""Yields the scripted batches in order; a ``BaseException`` batch fails the attempt."""

	def __init__(self, batches, *, block_after=True):
		self.batches = list(batches)
		self.block_after = block_after
		self.paths: list[str] = []
		self.closed = 0

	def iter_ndjson(self, path):
		self.paths.append(path)
		client = self

		async def stream():
			try:
				batch = client.batches.pop(0) if client.batches else None
				if isinstance(batch, BaseException):
					raise batch
				for item in batch or ():
					yield item
				if client.block_after:
					# A quiet stream: the consumer parks here until cancelled.
					while True:
						await asyncio.sleep(0.01)
						if client.batches:
							batch = client.batches.pop(0)
							if isinstance(batch, BaseException):
								raise batch
							for item in batch:
								yield item
			finally:
				# Mirrors HTTPX: the response is closed by the coroutine that owns it.
				client.closed += 1

		return stream()


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconStreamTestRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def wait_until(predicate, timeout=5.0):
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.01)
	return predicate()


def test_account_events_are_published_in_order(runtime):
	client = FakeAsyncClient([[{"type": "gameStart", "game": {"id": "g1"}}, {"type": "unknown"}]])
	events = []
	service = AsyncAccountEventService(client, runtime, on_publish=events.append)
	service.start()

	assert wait_until(lambda: len(events) == 1), events
	assert events[0].kind is AccountEventKind.GAME_START
	assert events[0].entity_id == "g1"
	assert service.state is AccountConnectionState.CONNECTED
	service.close()


def test_account_events_are_deduplicated(runtime):
	event = {"type": "gameStart", "game": {"id": "g1"}}
	client = FakeAsyncClient([[event, dict(event)]])
	published = []
	service = AsyncAccountEventService(client, runtime, on_publish=published.append)
	service.start()

	assert wait_until(lambda: service.get_event(0.0) is not None)
	time.sleep(0.1)
	assert len(published) == 1
	assert service.get_event(0.0) is None
	service.close()


def test_authentication_failure_is_terminal(runtime):
	client = FakeAsyncClient([LichessHTTPError(401)])
	service = AsyncAccountEventService(client, runtime)
	service.start()

	assert wait_until(lambda: service.state is AccountConnectionState.FAILED)
	assert service.terminal_reason is StreamTerminalReason.AUTHENTICATION
	service.close()


def test_transient_failure_retries_before_giving_up(runtime):
	client = FakeAsyncClient([LichessTimeoutError("slow"), [{"type": "gameStart", "game": {"id": "g2"}}]])
	events = []
	service = AsyncAccountEventService(
		client,
		runtime,
		reconnect_delay=0.01,
		max_reconnects=2,
		on_publish=events.append,
	)
	service.start()

	assert wait_until(lambda: len(events) == 1), service.state
	assert client.paths.count("/api/stream/event") >= 2
	service.close()


def test_close_cancels_the_task_without_joining_a_thread(runtime):
	client = FakeAsyncClient([[]])
	service = AsyncAccountEventService(client, runtime)
	service.start()
	assert wait_until(lambda: service.state is AccountConnectionState.CONNECTED)

	blocked_before = threading.active_count()
	service.close()

	assert service.state is AccountConnectionState.CLOSED
	assert runtime.wait_for_idle(5.0), "the stream task must be cancelled"
	assert client.closed >= 1, "the stream coroutine must close its own response"
	assert threading.active_count() <= blocked_before

def test_closing_twice_is_safe(runtime):
	client = FakeAsyncClient([[]])
	service = AsyncAccountEventService(client, runtime)
	service.start()
	service.close()
	service.close()
	assert service.state is AccountConnectionState.CLOSED


class FakeSession:
	def __init__(self):
		self.events = []
		self.snapshot = None
		self.reconnecting = 0
		self.errors = 0
		self.closed = 0
		self.begin_connections = 0

	def begin_connection(self):
		self.begin_connections += 1

	def apply_event(self, event):
		self.events.append(event)
		snapshot = type("Snapshot", (), {"revision": len(self.events)})()
		self.snapshot = snapshot
		return True

	def mark_reconnecting(self):
		self.reconnecting += 1

	def mark_error(self):
		self.errors += 1

	def close(self):
		self.closed += 1


def test_game_stream_publishes_snapshots(runtime):
	client = FakeAsyncClient(
		[[{"type": "gameFull", "id": "game-1"}, {"type": "gameState", "status": "started"}]]
	)
	session = FakeSession()
	service = AsyncOnlineGameStreamService(client, session, "game-1", runtime, queue_limit=8)
	service.start()

	first = service.get_snapshot(5.0)
	assert first is not None
	assert session.begin_connections == 1
	assert len(session.events) == 2
	service.close()
	assert session.closed == 1


def test_game_stream_rejects_a_different_game_id(runtime):
	client = FakeAsyncClient([[{"type": "gameFull", "id": "other-game"}]])
	session = FakeSession()
	service = AsyncOnlineGameStreamService(client, session, "game-1", runtime)
	service.start()

	assert wait_until(lambda: service.terminal_reason is not None)
	assert service.terminal_reason is StreamTerminalReason.PROTOCOL
	assert session.errors == 1
	service.close()
