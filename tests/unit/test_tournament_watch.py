from __future__ import annotations

import json
import threading
import time

import pytest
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
		def current_tournaments(self):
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


def _wait_for_kind(service: TournamentDiscoveryService, expected: str) -> list[TournamentWatchEvent]:
	deadline = time.monotonic() + 2
	events = []
	while time.monotonic() < deadline:
		events.extend(service.drain_events())
		if any(event.kind == expected for event in events):
			return events
		time.sleep(0.01)
	pytest.fail(f"timed out waiting for {expected} event")
