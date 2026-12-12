"""Tests for the coroutine-owned Lichess stream services.

The runtime is real (a thread with an owned loop) because that is the boundary
the product uses; the Lichess client is a deterministic fake so reconnect,
terminal and deduplication behaviour can be driven precisely without sleeps.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_streams import (
	AsyncAccountEventService,
	AsyncBroadcastRoundStreamService,
	AsyncOnlineGameStreamService,
	AsyncSpectatorStreamService,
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


def test_game_stream_retry_stop_preserves_session_until_final_close(runtime):
	session = FakeSession()
	service = AsyncOnlineGameStreamService(FakeAsyncClient([]), session, "game-1", runtime)
	service.stop(preserve_session=True)
	assert session.closed == 0
	service.close()
	assert session.closed == 1


def test_async_game_stream_publishes_recovered_snapshot_without_blocking(runtime):
	session = FakeSession()
	service = AsyncOnlineGameStreamService(
		FakeAsyncClient([]), session, "game-1", runtime, queue_limit=1
	)
	stale = SimpleNamespace(game_id="game-1", revision=1)
	recovered = SimpleNamespace(game_id="game-1", revision=2)
	assert service.publish_recovered_snapshot(stale)
	assert service.publish_recovered_snapshot(recovered)
	assert service.get_snapshot(0.01) is recovered
	with pytest.raises(ValueError, match="different game"):
		service.publish_recovered_snapshot(SimpleNamespace(game_id="other-game"))
	service.close()


def test_game_stream_rejects_a_different_game_id(runtime):
	client = FakeAsyncClient([[{"type": "gameFull", "id": "other-game"}]])
	session = FakeSession()
	service = AsyncOnlineGameStreamService(client, session, "game-1", runtime)
	service.start()

	assert wait_until(lambda: service.terminal_reason is not None)
	assert service.terminal_reason is StreamTerminalReason.PROTOCOL
	assert session.errors == 1
	service.close()


BROADCAST_PGN = (
    '[Event "Championship"]\n'
    '[Site "https://lichess.org/broadcast/championship/round-1/round001/game0001"]\n'
    '[White "Player One"]\n'
    '[Black "Player Two"]\n'
    '[Result "*"]\n'
    "\n"
    "1. e4 e5 *\n"
)
BROADCAST_COMPLETE = BROADCAST_PGN.replace('[Result "*"]', '[Result "1-0"]').replace(
    "1. e4 e5 *", "1. e4 e5 1-0"
)
BROADCAST_UPDATED = BROADCAST_PGN.replace("1. e4 e5 *", "1. e4 e5 2. Nf3 *")


class FakePgnClient:
    """Yields the scripted PGN batches in order; the stream ends after each batch."""

    def __init__(self, batches, *, block_after_last=True):
        self.batches = [list(batch) for batch in batches]
        self.block_after_last = block_after_last
        self.paths = []
        self.closed = 0

    def stream_text_lines(self, path, *, accept=None, read_timeout=None):
        self.paths.append((path, accept, read_timeout))
        client = self

        async def stream():
            try:
                if client.batches:
                    for line in client.batches.pop(0):
                        yield line
                    return
                if client.block_after_last:
                    while True:
                        await asyncio.sleep(0.01)
            finally:
                client.closed += 1

        return stream()


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_broadcast_stream_publishes_games_and_completion(runtime):
    client = FakePgnClient([BROADCAST_PGN.splitlines(keepends=True), BROADCAST_COMPLETE.splitlines(keepends=True)])
    service = AsyncBroadcastRoundStreamService(client, "round001", runtime, retry_delay_seconds=0.01)
    service.start()

    assert _wait_for(lambda: service.finished), "the stream should complete and stop"
    events = service.drain_events()
    kinds = [event.kind for event in events]
    # Every scripted batch ends the response, so the service reconnects before
    # delivering the final update.
    assert [kind for kind in kinds if kind in {"game", "complete"}] == ["game", "game", "complete"]
    assert "reconnecting" in kinds and "reconnected" in kinds
    assert events[0].game.game_id == "game0001"
    assert events[0].game.revision == 1
    assert [event.game.revision for event in events if event.kind == "game"] == [1, 2]
    # Parity with the thread service: a completed round leaves 'connected' set
    # because completion is delivered as an event, not a disconnection.
    assert service.connected is True
    assert client.paths[0][1] == "application/x-chess-pgn"
    service.close()


def test_broadcast_stream_deduplicates_identical_pgn(runtime):
    client = FakePgnClient(
        [
            BROADCAST_PGN.splitlines(keepends=True),
            BROADCAST_PGN.splitlines(keepends=True),
            BROADCAST_COMPLETE.splitlines(keepends=True),
        ]
    )
    service = AsyncBroadcastRoundStreamService(client, "round001", runtime, retry_delay_seconds=0.01)
    service.start()

    assert _wait_for(lambda: service.finished)
    games = [event for event in service.drain_events() if event.kind == "game"]
    assert [game.game.revision for game in games] == [1, 2], "an identical update must not bump the revision"
    service.close()


def test_broadcast_stream_close_is_immediate_and_cancels_the_task(runtime):
    client = FakePgnClient([BROADCAST_PGN.splitlines(keepends=True)])
    service = AsyncBroadcastRoundStreamService(client, "round001", runtime, retry_delay_seconds=0.01)
    service.start()
    assert _wait_for(lambda: service.connected)

    service.close(join_timeout=0)

    assert runtime.wait_for_idle(5.0), "the broadcast task must be cancelled"
    assert service.finished is True
    assert client.closed >= 1, "the stream must be closed by its own coroutine"


def test_broadcast_stream_rejects_an_invalid_round_id(runtime):
    with pytest.raises(ValueError):
        AsyncBroadcastRoundStreamService(FakePgnClient([]), "not a round id", runtime)


def test_broadcast_stream_reports_a_missing_round(runtime):
    class MissingClient(FakePgnClient):
        def stream_text_lines(self, path, *, accept=None, read_timeout=None):
            async def stream():
                raise LichessHTTPError(404)
                yield ""  # pragma: no cover

            return stream()

    service = AsyncBroadcastRoundStreamService(MissingClient([]), "round001", runtime)
    service.start()

    assert _wait_for(lambda: service.terminal_reason is not None)
    assert service.terminal_reason is StreamTerminalReason.NOT_FOUND
    events = service.drain_events()
    assert any(event.kind == "error" for event in events)
    service.close()


class FakeSpectatorSession:
    def __init__(self):
        self.snapshots = 0
        self.connecting = 0
        self.connected = 0
        self.reconnecting = 0
        self.failed = 0
        self.ended = 0
        self.closed = 0
        self.game_status = "started"
        self.snapshot = object()

    def mark_connecting(self):
        self.connecting += 1

    def mark_connected(self):
        self.connected += 1

    def mark_reconnecting(self):
        self.reconnecting += 1

    def mark_failed(self):
        self.failed += 1

    def mark_ended(self):
        self.ended += 1

    def close(self):
        self.closed += 1

    def apply_event(self, event):
        if event.get("status"):
            self.game_status = event["status"]
        self.snapshots += 1
        return True


def test_spectator_stream_publishes_snapshots_and_stops_when_the_game_ends(runtime):
    client = FakeAsyncClient(
        [
            [
                {"type": "gameFull", "id": "game0001"},
                {"type": "gameState", "status": "started"},
                {"type": "gameState", "status": "mate"},
            ]
        ]
    )
    session = FakeSpectatorSession()
    service = AsyncSpectatorStreamService(client, session, "game0001", runtime)
    service.start()

    assert _wait_for(lambda: service.wait(0.05)), "the spectator stream should end"
    snapshot = service.get_snapshot(0.1)
    assert snapshot is not None
    assert session.connected == 1
    assert session.ended == 1
    assert client.paths[-1] == "/api/stream/game/game0001"
    service.close()
    assert session.closed >= 1


def test_spectator_stream_close_cancels_the_task(runtime):
    client = FakeAsyncClient([[{"type": "gameFull", "id": "game0001"}]])
    session = FakeSpectatorSession()
    service = AsyncSpectatorStreamService(client, session, "game0001", runtime)
    service.start()
    assert _wait_for(lambda: session.connected == 1)

    service.close()

    assert runtime.wait_for_idle(5.0)
    assert client.closed >= 1
    assert session.closed == 1


def test_spectator_stream_rejects_an_invalid_game_id(runtime):
    with pytest.raises(ValueError):
        AsyncSpectatorStreamService(FakeAsyncClient([]), FakeSpectatorSession(), "bad id!", runtime)

BROADCAST_VARIANT_PGN = (
    '[Event "Championship"]\n'
    '[Site "https://lichess.org/broadcast/championship/round-1/round001/game0002"]\n'
    '[White "Player Three"]\n'
    '[Black "Player Four"]\n'
    '[Result "*"]\n'
    '[Variant "Chess960"]\n'
    "\n"
    "1. e4 e5 *\n"
)


def test_broadcast_stream_survives_one_unparseable_update(runtime):
	"""One bad game update must not end a round that is still being played."""
	client = FakePgnClient([(BROADCAST_VARIANT_PGN + "\n" + BROADCAST_PGN).splitlines(keepends=True)])
	service = AsyncBroadcastRoundStreamService(client, "round001", runtime, retry_delay_seconds=0.01)
	service.start()
	try:
		assert _wait_for(
			lambda: any(event.kind == "game" for event in service.drain_events())
		), "the parseable update should still be delivered"
		assert not service.finished, "the stream must stay open, not terminate"
	finally:
		service.close()


def test_broadcast_stream_publishes_the_first_snapshot_while_the_round_is_quiet(runtime):
	"""A round sends one snapshot and then nothing until the next move.

	The reader hands over non-empty lines only, so the blank line after the
	movetext never arrives. If the framer waits for the next block, the dialog
	stays at "connected, waiting for round games" for minutes although the game
	is right there in the response.
	"""
	# `stream_text_lines` drops empty lines, so the batch carries none: the
	# framer sees exactly what the live reader delivers. The response then stays
	# open, the way a quiet round does between moves.
	class QuietPgnClient(FakePgnClient):
		def stream_text_lines(self, path, *, accept=None, read_timeout=None):
			batch = self.batches.pop(0)

			async def stream():
				for line in batch:
					yield line
				while True:
					await asyncio.sleep(0.01)

			return stream()

	batch = [line for line in BROADCAST_PGN.splitlines(keepends=True) if line.strip()]
	client = QuietPgnClient([batch])
	service = AsyncBroadcastRoundStreamService(client, "round001", runtime, retry_delay_seconds=0.01)
	service.start()
	try:
		assert _wait_for(
			lambda: any(event.kind == "game" for event in service.drain_events()), timeout=3.0
		), "the opening snapshot must be published without waiting for another update"
		assert not service.finished, "the stream must stay open while the round is played"
	finally:
		service.close()


def test_broadcast_stream_parses_a_repeated_snapshot_with_an_indented_header(runtime):
	"""A repeated full snapshot must not merge into the previous one.

	The live reader hands the framer non-empty lines only, so the blank line a
	PGN uses between games never arrives. Lichess was observed sending the
	repeated snapshot's first tag line with leading whitespace; the merged
	snapshot then parsed as one game whose move list restarted at move 1, which
	python-chess reports as "illegal san" for a legal move.
	"""
	earlier = BROADCAST_PGN
	later = " " + BROADCAST_UPDATED
	batch = [line for line in (earlier + later).splitlines(keepends=True) if line.strip()]
	client = FakePgnClient([batch])
	service = AsyncBroadcastRoundStreamService(client, "round001", runtime, retry_delay_seconds=0.01)
	service.start()
	events = []
	try:
		deadline = time.monotonic() + 5.0
		while time.monotonic() < deadline:
			events.extend(service.drain_events())
			if len([event for event in events if event.kind == "game"]) >= 2:
				break
			time.sleep(0.01)
		assert not service.finished, "a repeated snapshot must not end the stream"
	finally:
		service.close()
	games = [event for event in events if event.kind == "game"]
	assert [event.game.revision for event in games] == [1, 2]
	assert len(games[-1].game.uci_moves) == 3
