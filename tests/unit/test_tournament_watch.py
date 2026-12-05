from __future__ import annotations

import json
import threading
import time

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.cache import LichessDataCache
from globalPlugins.accessibleLichess.accessible_lichess.lichess.tournament_watch import (
	ArenaTournament,
	LichessTournamentClient,
	TournamentDiscoveryService,
	TournamentGame,
	TournamentWatchEvent,
	parse_active_tournaments,
	parse_live_tournament_game,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse


def test_active_tournaments_uses_only_started_arena_tournaments() -> None:
	result = parse_active_tournaments({
		"created": [{"id": "waiting1", "fullName": "Starts soon"}],
		"started": [
			{
				"id": "active01",
				"fullName": "Hourly Blitz Arena",
				"nbPlayers": 120,
				"variant": {"key": "standard", "name": "Standard"},
				"clock": {"limit": 180, "increment": 0},
			},
			{"id": "active02", "fullName": "Chess960 Arena", "nbPlayers": 24},
		],
		"finished": [{"id": "finished", "fullName": "Done"}],
	})

	assert result == (
		ArenaTournament("active01", "Hourly Blitz Arena", "Standard", 120, 180, 0),
		ArenaTournament("active02", "Chess960 Arena", None, 24, None, None),
	)


def test_active_tournaments_rejects_malformed_payload_and_ids() -> None:
	with pytest.raises(ValueError, match="started"):
		parse_active_tournaments({"created": []})
	with pytest.raises(ValueError, match="tournament ID"):
		parse_active_tournaments({"started": [{"id": "bad/id", "fullName": "Bad"}]})


def test_tournament_game_parser_keeps_only_valid_games_in_progress() -> None:
	game = parse_live_tournament_game({
		"id": "game0001",
		"status": "started",
		"variant": "standard",
		"speed": "blitz",
		"rated": True,
		"players": {
			"white": {"user": {"name": "WhitePlayer"}, "rating": 1800},
			"black": {"user": {"name": "BlackPlayer"}, "rating": 1750},
		},
	})
	assert game == TournamentGame(
		"game0001", "WhitePlayer", "BlackPlayer", "standard", "blitz", True
	)
	assert game.label == "WhitePlayer versus BlackPlayer, blitz, rated"
	assert parse_live_tournament_game({"id": "game0002", "status": "mate"}) is None
	assert parse_live_tournament_game({"id": "game0003", "status": "aborted"}) is None


@pytest.mark.parametrize(
	"payload",
	[
		{"id": "short", "status": "started"},
		{"id": "game0001", "status": "started", "players": []},
		{"id": "game0001", "status": "started", "players": {"white": {"user": {"name": 5}}}},
	],
)
def test_tournament_game_parser_rejects_bad_rows(payload: dict) -> None:
	with pytest.raises(ValueError):
		parse_live_tournament_game(payload)


def test_tournament_client_uses_public_list_and_lightweight_game_stream() -> None:
	requests: list[tuple[str, dict[str, str]]] = []
	responses = [
		HTTPResponse(
			200,
			{},
			json.dumps({"started": [{"id": "arena001", "fullName": "Blitz", "nbPlayers": 20}]}).encode(),
		),
		HTTPResponse(
			200,
			{},
			b'{"id":"game0001","status":"started","players":{}}\n'
			b'{"id":"game0002","status":"mate","players":{}}\n',
		),
	]

	def transport(url: str, timeout: float, headers: dict[str, str]) -> HTTPResponse:
		requests.append((url, headers))
		return responses.pop(0)

	client = LichessTournamentClient(transport=transport)
	assert client.current_tournaments() == (ArenaTournament("arena001", "Blitz", None, 20, None, None),)
	games = tuple(client.live_games("arena001", threading.Event()))

	assert [game.game_id for game in games] == ["game0001"]
	assert requests[0][0].endswith("/api/tournament")
	assert requests[0][1]["Accept"] == "application/json"
	assert requests[1][0].endswith("/api/tournament/arena001/games?moves=false&tags=true")
	assert requests[1][1]["Accept"] == "application/x-ndjson"
	assert all("Authorization" not in headers for _, headers in requests)


def test_tournament_list_cache_expires_and_manual_refresh_bypasses_it() -> None:
	now = [0.0]
	calls = []
	payload = {"started": [{"id": "arena001", "fullName": "Blitz"}]}

	def transport(url: str, timeout: float, headers: dict[str, str]) -> HTTPResponse:
		calls.append(url)
		return HTTPResponse(200, {}, json.dumps(payload).encode())

	client = LichessTournamentClient(
		transport=transport,
		cache=LichessDataCache(clock=lambda: now[0]),
	)
	first = client.current_tournaments()
	assert client.current_tournaments() == first
	assert len(calls) == 1

	client.current_tournaments(force_refresh=True)
	assert len(calls) == 2
	now[0] += 15
	client.current_tournaments()
	assert len(calls) == 3


def test_tournament_client_validates_tournament_id_before_network_request() -> None:
	def unexpected_transport(*args) -> HTTPResponse:
		pytest.fail("invalid tournament IDs must not reach the network")

	client = LichessTournamentClient(transport=unexpected_transport)
	with pytest.raises(ValueError, match="tournament ID"):
		tuple(client.live_games("../oops", threading.Event()))


def test_discovery_service_fetches_tournaments_and_games_off_the_calling_thread() -> None:
	caller_thread = threading.current_thread().name
	worker_threads: list[str] = []

	class Stream:
		def iter_events(self, cancel_event):
			yield {"id": "game0001", "status": "started", "players": {}}
			yield {"id": "game0002", "status": "mate", "players": {}}

		def close(self):
			pass

	class Client:
		def begin_tournament_refresh(self):
			return 1

		def current_tournaments(self, *, force_refresh=False, refresh_generation=None):
			worker_threads.append(threading.current_thread().name)
			return (ArenaTournament("arena001", "Blitz", None, 20, None, None),)

		def open_live_games_stream(self, tournament_id):
			worker_threads.append(threading.current_thread().name)
			return Stream()

	service = TournamentDiscoveryService(Client())
	try:
		service.refresh_tournaments()
		events = _wait_for_kind(service, "tournaments")
		assert events[0].tournaments == (ArenaTournament("arena001", "Blitz", None, 20, None, None),)
		service.refresh_games("arena001")
		events = _wait_for_kind(service, "games_complete")
		games = [event.game for event in events if event.kind == "game"]
		assert [game.game_id for game in games] == ["game0001"]
		assert all(name != caller_thread for name in worker_threads)
	finally:
		service.close()


def test_discovery_service_cancel_closes_an_open_game_stream() -> None:
	entered = threading.Event()
	closed = threading.Event()
	allow_read = threading.Event()

	class Stream:
		def iter_events(self, cancel_event):
			entered.set()
			allow_read.wait(2)
			if not cancel_event.is_set():
				yield {"id": "game0001", "status": "started", "players": {}}

		def close(self):
			closed.set()
			allow_read.set()

	class Client:
		def open_live_games_stream(self, tournament_id):
			return Stream()

	service = TournamentDiscoveryService(Client())
	service.refresh_games("arena001")
	assert entered.wait(1)
	service.close()
	assert closed.is_set()
	assert service.wait(1)


def test_replacing_tournament_games_cancels_old_stream_and_tags_new_events() -> None:
	entered = {"arena001": threading.Event(), "arena002": threading.Event()}
	allow_old_read = threading.Event()
	allow_new_read = threading.Event()
	allowed = {"arena001": allow_old_read, "arena002": allow_new_read}
	streams = {}

	class Stream:
		def __init__(self, tournament_id):
			self.tournament_id = tournament_id

		def iter_events(self, _cancel_event):
			entered[self.tournament_id].set()
			allowed[self.tournament_id].wait(2)
			game_id = "game0001" if self.tournament_id == "arena001" else "game0002"
			yield {"id": game_id, "status": "started", "players": {}}

		def close(self):
			allowed[self.tournament_id].set()

	class Client:
		def open_live_games_stream(self, tournament_id):
			stream = Stream(tournament_id)
			streams[tournament_id] = stream
			return stream

	service = TournamentDiscoveryService(Client())
	try:
		first_request = service.refresh_games("arena001")
		assert entered["arena001"].wait(1)
		second_request = service.refresh_games("arena002")
		assert second_request > first_request
		assert entered["arena002"].wait(1)
		allow_new_read.set()
		assert service.wait(1)
		events = service.drain_events()
		game_events = [event for event in events if event.kind == "game"]
		assert [(event.tournament_id, event.request_id, event.game.game_id) for event in game_events] == [
			("arena002", second_request, "game0002")
		]
		assert streams["arena001"].tournament_id == "arena001"
	finally:
		service.close()


def test_cancel_games_invalidates_late_events_without_waiting_for_worker() -> None:
	entered = threading.Event()
	allow_read = threading.Event()

	class Stream:
		def iter_events(self, _cancel_event):
			entered.set()
			allow_read.wait(2)
			yield {"id": "game0001", "status": "started", "players": {}}

		def close(self):
			allow_read.set()

	class Client:
		def open_live_games_stream(self, _tournament_id):
			return Stream()

	service = TournamentDiscoveryService(Client())
	try:
		service.refresh_games("arena001")
		assert entered.wait(1)
		service.cancel_games()
		assert service.wait(1)
		assert not [event for event in service.drain_events() if event.kind == "game"]
	finally:
		service.close()


def test_thread_start_failure_rolls_back_the_unstarted_discovery_request(monkeypatch) -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.lichess import tournament_watch

	class FailingThread:
		def __init__(self, *args, **kwargs):
			pass

		def start(self):
			raise RuntimeError("thread start failed")

		def join(self, _timeout=None):
			raise AssertionError("must not join an unstarted thread")

	class Client:
		def begin_tournament_refresh(self):
			return 1

		def current_tournaments(self, *, force_refresh=False, refresh_generation=None):
			return ()

	monkeypatch.setattr(tournament_watch.threading, "Thread", FailingThread)
	service = TournamentDiscoveryService(Client())
	with pytest.raises(RuntimeError, match="thread start failed"):
		service.refresh_tournaments()

	assert service._requests == {}
	assert service._latest_request == {}
	assert service.wait(0)
	service.close()


def _wait_for_kind(service: TournamentDiscoveryService, expected: str) -> list[TournamentWatchEvent]:
	deadline = time.monotonic() + 2
	events = []
	while time.monotonic() < deadline:
		events.extend(service.drain_events())
		if any(event.kind == expected for event in events):
			return events
		time.sleep(0.01)
	pytest.fail(f"timed out waiting for {expected} event")
