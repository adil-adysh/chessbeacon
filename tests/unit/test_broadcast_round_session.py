from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import BroadcastGame
from globalPlugins.accessibleLichess.accessible_lichess.sessions.broadcast_round import (
	BroadcastRoundConnectionState,
	BroadcastRoundSession,
)


@dataclass
class FakeService:
	client: object
	round_id: str
	started: bool = False
	closed: bool = False

	def start(self) -> None:
		self.started = True

	def close(self, join_timeout: float = 1.0) -> None:
		self.closed = True


def make_game(game_id: str, moves: tuple[str, ...] = ("e2e4",), revision: int = 1) -> BroadcastGame:
	return BroadcastGame(
		game_id=game_id,
		white="White",
		black="Black",
		fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
		fens=("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",),
		uci_moves=moves,
		last_move_san="e4",
		result="*",
		pgn="1. e4 *",
		revision=revision,
	)


def test_retry_reuses_round_and_preserves_confirmed_games() -> None:
	services: list[FakeService] = []
	client = object()

	def factory(transport, round_id):
		service = FakeService(transport, round_id)
		services.append(service)
		return service

	session = BroadcastRoundSession(factory)
	session.open_round(client, "round001")
	first = services[0]
	session.apply_stream_events((SimpleNamespace(kind="game", game=make_game("game0001")),), generation=1)
	session.mark_disconnected()
	refreshed_client = object()

	assert session.snapshot().state is BroadcastRoundConnectionState.DISCONNECTED
	assert session.retry(refreshed_client) is True
	assert first.closed is True
	assert services[1].started is True
	assert services[1].client is refreshed_client
	assert session.snapshot().games["game0001"].uci_moves == ("e2e4",)
	assert session.snapshot().generation == 2
	session.apply_stream_events(
		(SimpleNamespace(kind="game", game=make_game("game0001", ("e2e4", "e7e5"), revision=1)),),
		generation=2,
	)
	assert session.snapshot().games["game0001"].revision == 2


def test_events_from_retired_round_generation_are_ignored() -> None:
	services: list[FakeService] = []
	session = BroadcastRoundSession(lambda client, round_id: _new_service(services, client, round_id))
	session.open_round(object(), "round001")
	session.open_round(object(), "round002")

	session.apply_stream_events((SimpleNamespace(kind="game", game=make_game("game0001")),), generation=1)

	assert session.snapshot().round_id == "round002"
	assert session.snapshot().games == {}


def test_deactivate_clears_round_state_and_allows_a_new_round() -> None:
	services: list[FakeService] = []
	session = BroadcastRoundSession(lambda client, round_id: _new_service(services, client, round_id))
	session.open_round(object(), "round001")
	session.apply_stream_events((SimpleNamespace(kind="game", game=make_game("game0001")),), generation=1)

	session.deactivate()
	assert session.snapshot().state is BroadcastRoundConnectionState.INACTIVE
	assert session.snapshot().games == {}
	assert services[0].closed is True

	session.open_round(object(), "round002")
	assert session.snapshot().round_id == "round002"
	assert session.snapshot().generation == 3


def _new_service(services: list[FakeService], client: object, round_id: str) -> FakeService:
	service = FakeService(client, round_id)
	services.append(service)
	return service


def test_completed_round_snapshot_installs_games_without_a_stream() -> None:
	session = BroadcastRoundSession(lambda *_args: (_ for _ in ()).throw(AssertionError("unexpected stream")))
	session.install_completed_games("round001", (make_game("game0001"),))
	snapshot = session.snapshot()
	assert snapshot.round_id == "round001"
	assert snapshot.state is BroadcastRoundConnectionState.COMPLETED
	assert snapshot.retry_available is False
	assert snapshot.games["game0001"].revision == 1
