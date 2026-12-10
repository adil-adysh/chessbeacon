"""Tests for coroutine-owned Arena discovery.

The runtime is real (a thread with an owned loop) because that is the boundary
the product uses; the HTTP client is a deterministic fake so cancellation,
caching and event coalescing can be driven without network access.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	RequestPriority,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_tournament_watch import (
	AsyncLichessTournamentClient,
	AsyncTournamentDiscoveryService,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.cache import LichessDataCache
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessHTTPError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.tournament_watch import (
	TournamentWatchEvent,
)

_TOURNAMENT_LIST = (
	'{"started": [{"id": "abcd1234", "fullName": "Test Arena", '
	'"variant": {"name": "Standard"}, "nbPlayers": 5, '
	'"clock": {"limit": 3, "increment": 0}}]}'
)


def _game_event(game_id: str) -> dict[str, object]:
	return {
		"id": game_id,
		"status": "started",
		"players": {
			"white": {"user": {"name": "white"}},
			"black": {"user": {"name": "black"}},
		},
		"variant": "standard",
		"speed": "blitz",
		"rated": True,
	}


def _finished_event(game_id: str) -> dict[str, object]:
	event = _game_event(game_id)
	event["status"] = "resign"
	return event


class FakeAsyncClient:
	"""Scripted tournament API: text responses and NDJSON batches per call."""

	def __init__(
		self,
		*,
		text: str | object = _TOURNAMENT_LIST,
		batches: list | None = None,
		block_after: bool = True,
	) -> None:
		self.text = text
		self.batches = list(batches or [])
		self.block_after = block_after
		self.text_paths: list[str] = []
		self.stream_paths: list[str] = []
		self.streams_opened = 0
		self.streams_closed = 0
		self.release = threading.Event()

	async def get_text(self, path: str, *, accept: str = "text/plain") -> str:
		self.text_paths.append(path)
		if isinstance(self.text, BaseException):
			raise self.text
		if not self.release.is_set():
			# A slow first request: it parks until the test releases it or the task
			# is cancelled, which is what "superseded refresh" looks like.
			while not self.release.is_set():
				await asyncio.sleep(0.01)
		return self.text

	def iter_ndjson(self, path: str, *, accept: str = "application/x-ndjson"):
		self.stream_paths.append(path)
		self.streams_opened += 1
		client = self

		async def stream():
			try:
				while client.batches:
					batch = client.batches.pop(0)
					if isinstance(batch, BaseException):
						raise batch
					for item in batch:
						yield item
				if client.block_after:
					# A quiet arena stream: the consumer parks here until cancelled.
					while True:
						await asyncio.sleep(0.01)
			finally:
				client.streams_closed += 1

		return stream()


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconDiscoveryTestRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


@pytest.fixture
def fast_client():
	client = FakeAsyncClient()
	client.release.set()
	return client


def _service(client: FakeAsyncClient, runtime, *, queue_limit: int = 64) -> AsyncTournamentDiscoveryService:
	return AsyncTournamentDiscoveryService(
		AsyncLichessTournamentClient(client, cache=LichessDataCache()),
		runtime,
		queue_limit=queue_limit,
	)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.01)
	return False


def _collect(
	service: AsyncTournamentDiscoveryService,
	expected: str,
	*,
	timeout: float = 5.0,
) -> list[TournamentWatchEvent]:
	events: list[TournamentWatchEvent] = []
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		events.extend(service.drain_events())
		if any(event.kind == expected for event in events):
			return events
		time.sleep(0.01)
	return events


class RecordingGateway:
	"""Stands in for ``AsyncLichessApiGateway`` at the scheduling boundary."""

	def __init__(self) -> None:
		self.identities: list[object] = []
		self.priorities: list[object] = []

	async def execute(self, identity, work, *, priority=None):
		self.identities.append(identity)
		self.priorities.append(priority)
		return await work()


def test_the_index_read_is_scheduled_through_the_gateway_when_present(runtime, fast_client):
	gateway = RecordingGateway()
	service = AsyncTournamentDiscoveryService(
		AsyncLichessTournamentClient(fast_client, cache=LichessDataCache(), gateway=gateway),
		runtime,
	)
	service.refresh_tournaments()
	events = _collect(service, "tournaments_complete")
	assert [event.kind for event in events] == ["tournaments", "tournaments_complete"]
	assert len(gateway.identities) == 1
	assert gateway.identities[0].endpoint == "/api/tournament"
	assert gateway.identities[0].semantics == "read"
	assert int(gateway.priorities[0]) == int(RequestPriority.FOREGROUND)
	service.close()


def test_tournament_index_is_fetched_once_and_then_served_from_cache(runtime, fast_client):
	service = _service(fast_client, runtime)
	first = service.refresh_tournaments()
	events = _collect(service, "tournaments_complete")
	kinds = [event.kind for event in events]
	assert kinds == ["tournaments", "tournaments_complete"]
	assert events[0].tournaments[0].name == "Test Arena"
	assert events[0].request_id == first

	second = service.refresh_tournaments(force_refresh=False)
	_collect(service, "tournaments_complete")
	assert second > first
	assert fast_client.text_paths == ["/api/tournament"]
	service.close()


def test_a_superseded_refresh_is_cancelled_and_only_the_newest_result_is_published(runtime):
	client = FakeAsyncClient()
	service = _service(client, runtime)
	first = service.refresh_tournaments()
	assert _wait_for(lambda: client.text_paths == ["/api/tournament"])
	second = service.refresh_tournaments()
	client.release.set()
	events = _collect(service, "tournaments_complete")
	tournaments = [event for event in events if event.kind == "tournaments"]
	assert [event.request_id for event in tournaments] == [second]
	assert first != second
	service.close()


def test_the_live_game_stream_publishes_deduplicated_games(runtime):
	client = FakeAsyncClient(
		batches=[
			[
				_game_event("game0001"),
				_game_event("game0001"),
				_finished_event("game0002"),
				_game_event("game0003"),
			]
		],
		block_after=False,
	)
	service = _service(client, runtime)
	request_id = service.refresh_games("abcd1234")
	events = _collect(service, "games_complete")
	games = [event.game.game_id for event in events if event.kind == "game"]
	assert games == ["game0001", "game0003"]
	assert all(event.request_id == request_id for event in events)
	complete = next(event for event in events if event.kind == "games_complete")
	assert complete.processed_games == 4
	assert client.stream_paths == [
		"/api/tournament/abcd1234/games?moves=false&tags=true"
	]
	service.close()


def test_progress_is_reported_for_events_that_are_not_new_games(runtime):
	# Fifty updates that are not new games produce a progress event, not silence.
	client = FakeAsyncClient(batches=[[_finished_event("game0001")] * 50], block_after=False)
	service = _service(client, runtime)
	service.refresh_games("abcd1234")
	events = _collect(service, "games_complete")
	progress = [event for event in events if event.kind == "progress"]
	assert progress and progress[0].processed_games == 50
	service.close()


def test_close_cancels_a_quiet_stream_and_closes_it_promptly(runtime):
	client = FakeAsyncClient(batches=[], block_after=True)
	service = _service(client, runtime)
	service.refresh_games("abcd1234")
	assert _wait_for(lambda: client.streams_opened == 1)

	started = time.monotonic()
	service.close()
	assert time.monotonic() - started < 0.5
	assert _wait_for(lambda: client.streams_closed == 1)
	assert _wait_for(lambda: service.pending_requests == 0)


def test_close_is_nonblocking_and_flagged_for_the_dialog(runtime, fast_client):
	service = _service(fast_client, runtime)
	assert service.nonblocking_close is True
	service.close()
	service.close()
	with pytest.raises(RuntimeError):
		service.refresh_tournaments()


def test_a_failed_request_publishes_one_error_event(runtime):
	client = FakeAsyncClient(text=LichessHTTPError(503))
	client.release.set()
	service = _service(client, runtime)
	request_id = service.refresh_tournaments()
	events = _collect(service, "error")
	errors = [event for event in events if event.kind == "error"]
	assert len(errors) == 1
	assert errors[0].request_id == request_id
	assert errors[0].tournament_id is None
	service.close()


def test_cancelling_a_games_request_publishes_nothing_further(runtime):
	client = FakeAsyncClient(batches=[[_game_event("game0001")]], block_after=True)
	service = _service(client, runtime)
	service.refresh_games("abcd1234")
	events = _collect(service, "game")
	assert [event.kind for event in events] == ["game"]
	service.cancel_games()
	assert _wait_for(lambda: service.pending_requests == 0)
	assert service.drain_events() == ()
	assert _wait_for(lambda: client.streams_closed == 1)
	service.close()


def test_an_invalid_tournament_id_is_rejected_without_submitting(runtime, fast_client):
	service = _service(fast_client, runtime)
	with pytest.raises(ValueError):
		service.refresh_games("short")
	assert service.pending_requests == 0
	service.close()


def test_publishing_drops_oldest_events_instead_of_blocking_the_loop(runtime):
	client = FakeAsyncClient(
		batches=[[_game_event(f"game{index:04d}") for index in range(5)]],
		block_after=False,
	)
	service = _service(client, runtime, queue_limit=2)
	service.refresh_games("abcd1234")
	events = _collect(service, "games_complete")
	# The bounded queue keeps the newest events (including completion) rather than
	# stalling the loop waiting for the UI timer.
	assert service.dropped_events > 0
	assert events[-1].kind == "games_complete"
	assert "game0004" in [event.game.game_id for event in events if event.game is not None]
	service.close()


def test_a_refused_submission_leaves_no_pending_request():
	closed_runtime = ApplicationRuntime(name="ChessBeaconDiscoveryClosedRuntime")
	closed_runtime.start()
	closed_runtime.shutdown(timeout=2.0)
	client = FakeAsyncClient()
	client.release.set()
	service = AsyncTournamentDiscoveryService(
		AsyncLichessTournamentClient(client, cache=LichessDataCache()),
		closed_runtime,
	)
	with pytest.raises(RuntimeError):
		service.refresh_tournaments()
	assert service.pending_requests == 0
	service.close()


def test_the_client_rejects_an_invalid_tournament_list(runtime):
	client = FakeAsyncClient(text="not json")
	client.release.set()
	service = _service(client, runtime)
	service.refresh_tournaments()
	events = _collect(service, "error")
	assert "invalid JSON" in (events[-1].error or "")
	service.close()
