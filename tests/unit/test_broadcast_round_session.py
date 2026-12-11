from __future__ import annotations

from dataclasses import dataclass, field, replace
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_models import (
	BroadcastGameSummary,
	BroadcastRound,
	BroadcastRoundDetails,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.clock_models import (
	ClockFreshness,
	ClockSource,
	ClockState,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import (
	BroadcastGame,
	parse_broadcast_pgn,
	parse_broadcast_round_details,
)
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
	events: list[object] = field(default_factory=list)

	def start(self) -> None:
		self.started = True

	def close(self, join_timeout: float = 1.0) -> None:
		self.closed = True

	def drain_events(self, limit: int = 256) -> tuple[object, ...]:
		drained = tuple(self.events[:limit])
		del self.events[:limit]
		return drained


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


def test_session_timer_drain_applies_active_service_events() -> None:
	services: list[FakeService] = []
	session = BroadcastRoundSession(lambda client, round_id: _new_service(services, client, round_id))
	session.open_round(object(), "round001")
	services[0].events.append(SimpleNamespace(kind="game", game=make_game("game0001")))

	events = session.drain_events()

	assert len(events) == 1
	assert session.snapshot().games["game0001"].uci_moves == ("e2e4",)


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


def test_broadcast_clock_ticks_from_the_first_snapshot_and_rebases_on_new_measurements() -> None:
	now = [10.0]
	services: list[FakeService] = []
	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		clock=lambda: now[0],
	)
	session.open_round(object(), "round001")
	initial = make_game("game0001", ("e2e4",))
	initial = replace(
		initial, white_clock_centiseconds=100_000, black_clock_centiseconds=50_000,
	)
	session.apply_stream_events((SimpleNamespace(kind="game", game=initial),), generation=1)

	# A live game is on the clock for the side to move from the first measurement,
	# not only after a later move arrives: the position says Black is to move.
	reading = session.clock_reading("game0001")
	assert reading.source is ClockSource.OFFICIAL_BROADCAST
	assert reading.state is ClockState.ESTIMATED
	assert reading.freshness is ClockFreshness.ESTIMATED
	assert reading.active_color == "black"
	assert (reading.white_ms, reading.black_ms) == (1_000_000, 500_000)

	now[0] += 5
	ticking = session.clock_reading("game0001")
	assert (ticking.white_ms, ticking.black_ms) == (1_000_000, 495_000)

	# A repeated identical update keeps the same measurement and does not restart
	# the countdown.
	session.apply_stream_events((SimpleNamespace(kind="game", game=initial),), generation=1)
	now[0] += 5
	still_ticking = session.clock_reading("game0001")
	assert (still_ticking.white_ms, still_ticking.black_ms) == (1_000_000, 490_000)

	# A distinct server measurement rebases the countdown to the new values.
	continued = replace(
		initial,
		uci_moves=("e2e4", "e7e5"),
		white_clock_centiseconds=99_000,
		black_clock_centiseconds=48_000,
		revision=2,
	)
	session.apply_stream_events((SimpleNamespace(kind="game", game=continued),), generation=1)
	now[0] += 5

	rebased = session.clock_reading("game0001")
	assert rebased.state is ClockState.ESTIMATED
	assert rebased.freshness is ClockFreshness.ESTIMATED
	assert rebased.active_color == "black"
	assert (rebased.white_ms, rebased.black_ms) == (990_000, 475_000)


def test_a_paused_side_clock_change_does_not_restart_the_running_countdown() -> None:
	now = [10.0]
	services: list[FakeService] = []
	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		clock=lambda: now[0],
	)
	session.open_round(object(), "round001")
	initial = replace(
		make_game("game0001", ("e2e4",)),
		white_clock_centiseconds=100_000,
		black_clock_centiseconds=50_000,
	)
	session.apply_stream_events((SimpleNamespace(kind="game", game=initial),), generation=1)
	assert session.clock_reading("game0001").active_color == "black"

	# A later update only refreshes White's (paused) clock. Black is still to move,
	# so Black's countdown must continue from its original measurement instead of
	# jumping back to the full value.
	now[0] += 10
	paused_side_refresh = replace(initial, white_clock_centiseconds=99_000, revision=2)
	session.apply_stream_events(
		(SimpleNamespace(kind="game", game=paused_side_refresh),),
		generation=1,
	)

	reading = session.clock_reading("game0001")
	assert reading.active_color == "black"
	assert reading.white_ms == 990_000
	assert reading.black_ms == 490_000



@pytest.mark.parametrize("pgn_has_clocks", [True, False])
def test_round_detail_think_time_anchors_the_live_clock(pgn_has_clocks: bool) -> None:
	now = [10.0]
	services: list[FakeService] = []
	executor = FakeExecutor()
	scheduler = FakeScheduler()
	requested: list[str] = []

	def details_loader(_client, _account_id, round_id):
		requested.append(round_id)
		return BroadcastRoundDetails(
			BroadcastRound("round001", "Round", "round001", "https://lichess.org/broadcast/x", True),
			(
				BroadcastGameSummary(
					"game0001",
					white_clock_centiseconds=100_000,
					black_clock_centiseconds=50_000,
					think_time_raw=120,
					last_move="e2e4",
					fen=make_game("game0001").fen,
				),
			),
		)

	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		details_loader=details_loader,
		executor=executor,
		scheduler=scheduler,
		clock=lambda: now[0],
	)
	session.open_round(object(), "round001")
	game = replace(
		make_game("game0001", ("e2e4",)),
		white_clock_centiseconds=100_000 if pgn_has_clocks else None,
		black_clock_centiseconds=50_000 if pgn_has_clocks else None,
	)
	session.apply_stream_events((SimpleNamespace(kind="game", game=game),), generation=1)
	if pgn_has_clocks:
		assert session.clock_reading("game0001").black_ms == 500_000

	if scheduler.jobs:
		scheduler.fire()
		executor.run_next()

	assert requested == ["round001"]
	reading = session.clock_reading("game0001")
	assert reading.active_color == "black"
	# Black's clock is the post-move value minus the server's elapsed think time,
	# not minus the local time since the PGN update arrived.
	assert reading.white_ms == 1_000_000
	assert reading.black_ms == 380_000
	assert reading.freshness is ClockFreshness.ESTIMATED


def test_a_stale_round_detail_summary_does_not_roll_the_clock_back() -> None:
	now = [10.0]
	services: list[FakeService] = []
	executor = FakeExecutor()
	scheduler = FakeScheduler()

	def details_loader(_client, _account_id, _round_id):
		return BroadcastRoundDetails(
			BroadcastRound("round001", "Round", "round001", "https://lichess.org/broadcast/x", True),
			(
				BroadcastGameSummary(
					"game0001",
					white_clock_centiseconds=99_000,
					black_clock_centiseconds=48_000,
					think_time_raw=30,
					last_move="e2e4",
				),
			),
		)

	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		details_loader=details_loader,
		executor=executor,
		scheduler=scheduler,
		clock=lambda: now[0],
	)
	session.open_round(object(), "round001")
	game = replace(
		make_game("game0001", ("e2e4", "e7e5")),
		white_clock_centiseconds=99_000,
		black_clock_centiseconds=48_000,
	)
	session.apply_stream_events((SimpleNamespace(kind="game", game=game),), generation=1)

	scheduler.fire()
	executor.run_next()

	# The detail payload still describes ply 1 while the stream already has ply 2.
	reading = session.clock_reading("game0001")
	assert reading.active_color == "black"
	assert reading.black_ms == 480_000


def _live_game(movetext: str) -> BroadcastGame:
	return parse_broadcast_pgn(
		'[Event "Round"]\n[GameURL "https://lichess.org/broadcast/event/round001/game0001"]'
		f'\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n{movetext} *\n'
	)


def _live_details(game: BroadcastGame) -> BroadcastRoundDetails:
	return parse_broadcast_round_details({
		"round": {"id": "round001", "name": "Round", "url": "https://lichess.org/broadcast/x"},
		"games": [{
			"id": game.game_id, "status": "*", "fen": game.fen, "lastMove": game.uci_moves[-1],
			"players": [{"clock": 30_000}, {"clock": 25_000}], "thinkTime": 30,
		}],
	})


def test_stale_round_details_cannot_anchor_a_repeated_last_move() -> None:
	older = _live_game("1. Nf3")
	live = _live_game("1. Nf3 Nf6 2. Ng1 Ng8 3. Nf3 {[%clk 0:04:50]}")
	details = _live_details(older)
	executor, scheduler = FakeExecutor(), FakeScheduler()
	session = BroadcastRoundSession(
		FakeService, details_loader=lambda *_: details, executor=executor,
		scheduler=scheduler, clock=lambda: 10.0,
	)
	session.open_round(object(), "round001")
	session.apply_confirmed_game(live)
	scheduler.fire()
	executor.run_next()

	reading = session.clock_reading("game0001")
	assert reading.white_ms == 290_000
	assert reading.black_ms is None


def test_broadcast_clocks_apply_server_timing_only_to_the_confirmed_position() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.broadcast_clocks import (
		BroadcastRoundClocks,
	)

	game = _live_game("1. Nf3")
	clocks = BroadcastRoundClocks(lambda: 15.0)
	summary = _live_details(game).games[0]
	assert not clocks.apply_details(game, replace(summary, fen=game.fens[0]), revision=1, received_at=10.0)
	assert clocks.reading(game.game_id) is None

	assert clocks.apply_details(game, summary, revision=1, received_at=10.0)
	reading = clocks.reading(game.game_id)
	assert reading is not None
	assert (reading.white_ms, reading.black_ms, reading.active_color) == (300_000, 215_000, "black")
	assert not clocks.apply_details(game, summary, revision=1, received_at=15.0)
	assert clocks.reading(game.game_id) == reading


def _championship_game(movetext: str) -> BroadcastGame:
	return parse_broadcast_pgn(
		'[Event "Championship"]\n[GameURL "https://lichess.org/broadcast/event/round001/game0001"]\n'
		'[TimeControl "120\'/40m + 30\'/end, 30/move from move 41"]\n'
		'[FEN "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 39"]\n'
		f'[Result "*"]\n\n39. Nf3 {{[%clk 0:01:10]}} Nf6 {{[%clk 0:01:20]}} {movetext} *\n'
	)


def test_broadcast_stage_and_increment_use_recorded_time_for_each_side() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
		spectator_history_from_broadcast,
	)

	game = _championship_game("40. Ng1 {[%clk 0:30:58]} Ng8 {[%clk 0:30:55]} 41. e4 {[%clk 0:31:12]}")
	history = spectator_history_from_broadcast(game)
	assert history.time_control == "120'/40m + 30'/end, 30/move from move 41"
	assert [(c.white_ms, c.black_ms) for c in history.clock_history[3:]] == [
		(1_858_000, 80_000), (1_858_000, 1_855_000), (1_872_000, 1_855_000),
	]
	now = [10.0]
	session = BroadcastRoundSession(FakeService, clock=lambda: now[0])
	session.open_round(object(), "round001")
	session.apply_confirmed_game(game)
	now[0] = 15.0
	reading = session.clock_reading(game.game_id)
	assert (reading.white_ms, reading.black_ms, reading.active_color) == (1_872_000, 1_850_000, "black")


def test_missing_pgn_clock_at_stage_boundary_waits_for_matching_server_values() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.broadcast_clocks import (
		BroadcastRoundClocks,
	)

	game = _championship_game("40. Ng1")
	now = [10.0]
	clocks = BroadcastRoundClocks(lambda: now[0])
	clocks.apply_pgn(game, None)
	now[0] = 15.0
	reading = clocks.reading(game.game_id)
	assert (reading.white_ms, reading.black_ms, reading.active_color) == (70_000, 80_000, None)
	assert reading.freshness is ClockFreshness.RETAINED
	details = replace(
		_live_details(game).games[0], white_clock_centiseconds=185_800, black_clock_centiseconds=8_000,
		think_time_raw=5,
	)
	assert clocks.apply_details(game, details, revision=1, received_at=15.0)
	clocks.apply_pgn(game, game)
	reading = clocks.reading(game.game_id)
	assert (reading.white_ms, reading.black_ms, reading.active_color) == (1_858_000, 75_000, "black")


@pytest.mark.parametrize("tag", ["300+5d", "*300"])
def test_delay_and_hourglass_use_reported_clock_balances_without_an_inferred_countdown(tag: str) -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.broadcast_clocks import (
		BroadcastRoundClocks,
	)

	game = replace(_live_game("1. e4 {[%clk 0:04:59]}"), time_control=tag)
	now = [10.0]
	clocks = BroadcastRoundClocks(lambda: now[0])
	clocks.apply_pgn(game, None)
	assert clocks.reading(game.game_id).active_color is None
	details = replace(_live_details(game).games[0], think_time_raw=None)
	assert clocks.apply_details(game, details, revision=1, received_at=10.0)
	now[0] = 15.0
	reading = clocks.reading(game.game_id)
	assert (reading.white_ms, reading.black_ms, reading.active_color) == (300_000, 250_000, None)


def test_same_position_pgn_metadata_keeps_server_clock_anchor() -> None:
	game = _live_game("1. e4 {[%clk 0:05:00]} e5 {[%clk 0:04:10]} 2. Nf3 {[%clk 0:05:00]}")
	now = [10.0]
	executor, scheduler = FakeExecutor(), FakeScheduler()
	session = BroadcastRoundSession(
		FakeService, details_loader=lambda *_: _live_details(game), executor=executor,
		scheduler=scheduler, clock=lambda: now[0],
	)
	session.open_round(object(), "round001")
	session.apply_confirmed_game(game)
	scheduler.fire()
	executor.run_next()
	assert session.clock_reading("game0001").black_ms == 220_000

	now[0] = 15.0
	session.apply_confirmed_game(replace(game, white="Updated White"))

	assert session.clock_reading("game0001").black_ms == 215_000


@pytest.mark.parametrize("has_placeholder", [False, True])
def test_upcoming_round_recovers_first_moves_after_the_stream_stops(has_placeholder: bool) -> None:
	latest = _live_game("1. e4 e5")
	details = _live_details(latest)
	upcoming = replace(details, round=replace(details.round, ongoing=False), games=())
	# Some relays publish the game identity before its position appears in JSON.
	started = replace(details, round=replace(details.round, ongoing=True), games=(replace(details.games[0], fen=None),))
	observations = iter((upcoming, started))
	executor, scheduler = FakeExecutor(), FakeScheduler()
	exports = []
	session = BroadcastRoundSession(
		FakeService,
		details_loader=lambda *_: next(observations),
		pgn_loader=lambda *args: exports.append(args[-1]) or (latest,),
		executor=executor,
		scheduler=scheduler,
	)
	generation = session.open_round(object(), "round001")
	if has_placeholder:
		session.apply_confirmed_game(_live_game(""))
	session.apply_stream_events((SimpleNamespace(kind="error"),), generation=generation)

	scheduler.fire()
	executor.fail_next(RuntimeError("Temporary round detail failure"))
	scheduler.fire()
	executor.run_next()
	assert exports == []
	scheduler.fire()
	executor.run_next()

	assert exports == ["round001"]
	assert session.snapshot().games["game0001"].uci_moves == ("e2e4", "e7e5")
	assert session.snapshot().generation == generation
	session.apply_stream_events(
		(SimpleNamespace(kind="game", game=_live_game("1. e4 e5 2. Nf3")),), generation=generation,
	)
	assert session.snapshot().games["game0001"].uci_moves == ("e2e4", "e7e5", "g1f3")


@pytest.mark.parametrize("pgn_extends_current", [True, False])
def test_round_details_ahead_of_stream_recovers_only_confirmed_pgn_continuation(
	pgn_extends_current: bool,
) -> None:
	first = _live_game("1. e4 {[%clk 0:05:00]}")
	latest = _live_game("1. e4 e5 2. Nf3")
	export = latest if pgn_extends_current else _live_game("1. d4 d5 2. Nf3")
	details = _live_details(latest)
	executor, scheduler = FakeExecutor(), FakeScheduler()
	loads = []
	session = BroadcastRoundSession(
		FakeService, details_loader=lambda *_: details, pgn_loader=lambda *args: loads.append(args[-1]) or (export,),
		executor=executor, scheduler=scheduler, clock=lambda: 10.0,
	)
	session.open_round(object(), "round001")
	session.apply_confirmed_game(first)
	scheduler.fire()
	executor.run_next()

	assert loads == ["round001"]
	accepted = session.snapshot().games["game0001"]
	assert accepted.uci_moves == (("e2e4", "e7e5", "g1f3") if pgn_extends_current else ("e2e4",))
	if pgn_extends_current:
		assert session.clock_reading("game0001").black_ms == 220_000


def test_round_catch_up_uses_the_clock_observation_before_loading_pgn() -> None:
	first = _live_game("1. e4 {[%clk 0:05:00]}")
	latest = _live_game("1. e4 e5 2. Nf3")
	now = [10.0]

	def load_pgn(*_args):
		now[0] = 15.0
		return (latest,)

	executor, scheduler = FakeExecutor(), FakeScheduler()
	session = BroadcastRoundSession(
		FakeService, details_loader=lambda *_: _live_details(latest), pgn_loader=load_pgn,
		executor=executor, scheduler=scheduler, clock=lambda: now[0],
	)
	session.open_round(object(), "round001")
	session.apply_confirmed_game(first)
	scheduler.fire()
	executor.run_next()

	assert session.clock_reading("game0001").black_ms == 215_000


def test_round_catch_up_does_not_roll_back_a_stream_move_arriving_during_export() -> None:
	first = _live_game("1. e4 {[%clk 0:05:00]}")
	exported = _live_game("1. e4 e5 2. Nf3")
	latest = _live_game("1. e4 e5 2. Nf3 Nc6")

	def load_pgn(*_args):
		session.apply_stream_events((SimpleNamespace(kind="game", game=latest),), generation=1)
		return (exported,)

	executor, scheduler = FakeExecutor(), FakeScheduler()
	session = BroadcastRoundSession(
		FakeService, details_loader=lambda *_: _live_details(exported), pgn_loader=load_pgn,
		executor=executor, scheduler=scheduler, clock=lambda: 10.0,
	)
	session.open_round(object(), "round001")
	session.apply_confirmed_game(first)
	scheduler.fire()
	executor.run_next()

	assert session.snapshot().games["game0001"].uci_moves == ("e2e4", "e7e5", "g1f3", "b8c6")
	assert session.snapshot().revision == 2


def test_other_broadcast_game_update_does_not_reset_selected_clock() -> None:
	now = [10.0]
	services: list[FakeService] = []
	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		clock=lambda: now[0],
	)
	session.open_round(object(), "round001")
	game_a = replace(
		make_game("game0001", ("e2e4",)),
		white_clock_centiseconds=100_000,
		black_clock_centiseconds=50_000,
	)
	session.apply_stream_events((SimpleNamespace(kind="game", game=game_a),), generation=1)
	active_a = replace(
		game_a,
		uci_moves=("e2e4", "e7e5"),
		white_clock_centiseconds=99_000,
		black_clock_centiseconds=48_000,
	)
	session.apply_stream_events((SimpleNamespace(kind="game", game=active_a),), generation=1)
	now[0] += 2
	game_b = replace(
		make_game("game0002"),
		white_clock_centiseconds=30_000,
		black_clock_centiseconds=30_000,
	)
	session.apply_stream_events((SimpleNamespace(kind="game", game=game_b),), generation=1)

	assert session.clock_reading("game0001").black_ms == 478_000
	# game0002 is live too, so its side to move ticks from its own measurement.
	assert session.clock_reading("game0002").state is ClockState.ESTIMATED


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


class FakeExecutor:
	def __init__(self) -> None:
		self.jobs = []

	def submit(self, task, complete) -> None:
		self.jobs.append((task, complete))

	def run_next(self) -> None:
		task, complete = self.jobs.pop(0)
		try:
			result = task()
		except RuntimeError as error:
			complete(None, error)
		else:
			complete(result, None)

	def fail_next(self, error: Exception) -> None:
		_task, complete = self.jobs.pop(0)
		complete(None, error)


class FakeScheduler:
	def __init__(self) -> None:
		self.jobs = []

	def schedule(self, delay, callback):
		job = [delay, callback, False]
		self.jobs.append(job)
		return job

	def cancel(self, job) -> None:
		job[2] = True

	def fire(self) -> None:
		job = self.jobs.pop(0)
		if not job[2]:
			job[1]()


def test_multiple_ambiguous_game_updates_share_one_round_pgn_export() -> None:
	services: list[FakeService] = []
	executor = FakeExecutor()
	scheduler = FakeScheduler()
	loads = []
	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		pgn_loader=lambda _client, _account, round_id: loads.append(round_id) or (
			make_game("game0001", ("d2d4",)),
			make_game("game0002", ("c2c4",)),
		),
		executor=executor,
		scheduler=scheduler,
		clock=lambda: 10.0,
	)
	session.open_round(object(), "round001", account_id="user1")
	session.apply_confirmed_game(make_game("game0001", ("e2e4",)))
	session.apply_confirmed_game(make_game("game0002", ("e2e4",)))

	session.apply_stream_events(
		(
			SimpleNamespace(kind="game", game=make_game("game0001", ("d2d4",))),
			SimpleNamespace(kind="game", game=make_game("game0002", ("c2c4",))),
		),
		generation=1,
	)

	assert len(scheduler.jobs) == 1
	scheduler.fire()
	assert len(executor.jobs) == 1
	executor.run_next()
	assert loads == ["round001"]
	assert session.snapshot().games["game0001"].uci_moves == ("d2d4",)
	assert session.snapshot().games["game0002"].uci_moves == ("c2c4",)
	assert session.snapshot().authoritative_corrections == frozenset({"game0001", "game0002"}), session._correction_revisions


def test_correction_result_from_retired_round_is_ignored() -> None:
	services: list[FakeService] = []
	executor = FakeExecutor()
	scheduler = FakeScheduler()
	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		pgn_loader=lambda *_args: (make_game("game0001", ("d2d4",)),),
		executor=executor,
		scheduler=scheduler,
	)
	session.open_round(object(), "round001", account_id="user1")
	session.apply_confirmed_game(make_game("game0001", ("e2e4",)))
	session.apply_stream_events(
		(SimpleNamespace(kind="game", game=make_game("game0001", ("d2d4",))),),
		generation=1,
	)
	scheduler.fire()
	session.open_round(object(), "round002", account_id="user1")
	executor.run_next()

	assert session.snapshot().round_id == "round002"
	assert session.snapshot().games == {}


def test_correction_metadata_survives_following_ordinary_game_update() -> None:
	services: list[FakeService] = []
	session = BroadcastRoundSession(lambda client, round_id: _new_service(services, client, round_id))
	session.open_round(object(), "round001")
	session.apply_confirmed_game(make_game("game0001", ("e2e4",)))
	corrected = session.apply_confirmed_game(
		make_game("game0001", ("d2d4",)), allow_correction=True
	)
	assert corrected is not None

	session.apply_stream_events(
		(SimpleNamespace(kind="game", game=make_game("game0001", ("d2d4", "d7d5"))),),
		generation=1,
	)

	snapshot = session.snapshot()
	assert snapshot.authoritative_corrections == frozenset({"game0001"})
	assert snapshot.correction_revisions["game0001"] == corrected.revision
	assert snapshot.correction_games["game0001"].uci_moves == ("d2d4",)
	assert snapshot.games["game0001"].uci_moves == ("d2d4", "d7d5")


def test_authoritative_broadcast_correction_reanchors_clock_to_corrected_side_and_values() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import parse_broadcast_pgn

	now = [10.0]
	services: list[FakeService] = []
	executor = FakeExecutor()
	scheduler = FakeScheduler()
	corrected = parse_broadcast_pgn(
		'[Event "Round"]\n[GameURL "https://lichess.org/broadcast/event/round001/game0001"]\n'
		'[White "A"]\n[Black "B"]\n[Result "*"]\n\n'
		'1. d4 {[%clk 0:04:50]} d5 {[%clk 0:04:51]} *\n'
	)
	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		pgn_loader=lambda *_args: (corrected,),
		executor=executor,
		scheduler=scheduler,
		clock=lambda: now[0],
	)
	session.open_round(object(), "round001", account_id="user1")
	base = parse_broadcast_pgn(
		'[Event "Round"]\n[GameURL "https://lichess.org/broadcast/event/round001/game0001"]\n'
		'[White "A"]\n[Black "B"]\n[Result "*"]\n\n'
		'1. e4 {[%clk 0:04:59]} e5 {[%clk 0:04:58]} *\n'
	)
	continued = parse_broadcast_pgn(
		'[Event "Round"]\n[GameURL "https://lichess.org/broadcast/event/round001/game0001"]\n'
		'[White "A"]\n[Black "B"]\n[Result "*"]\n\n'
		'1. e4 {[%clk 0:04:59]} e5 {[%clk 0:04:58]} '
		'2. Nf3 {[%clk 0:04:57]} *\n'
	)
	session.apply_confirmed_game(base)
	session.apply_stream_events((SimpleNamespace(kind="game", game=continued),), generation=1)
	assert session.clock_reading("game0001").active_color == "black"

	candidate = replace(corrected, revision=10)
	session.apply_stream_events((SimpleNamespace(kind="game", game=candidate),), generation=1)
	scheduler.fire()
	executor.run_next()
	now[0] += 2
	reading = session.clock_reading("game0001")

	assert reading.active_color == "white"
	assert reading.white_ms == 288_000
	assert reading.black_ms == 291_000


def test_shortened_authoritative_correction_without_clocks_marks_retained_clock_stale() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import parse_broadcast_pgn

	now = [10.0]
	services: list[FakeService] = []
	executor = FakeExecutor()
	scheduler = FakeScheduler()
	url = "https://lichess.org/broadcast/event/round001/game0001"
	def pgn(moves: str) -> str:
		return (
			f'[Event "Round"]\n[GameURL "{url}"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n'
			f"{moves} *\n"
		)

	corrected = parse_broadcast_pgn(pgn("1. d4"))
	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		pgn_loader=lambda *_args: (corrected,),
		executor=executor,
		scheduler=scheduler,
		clock=lambda: now[0],
	)
	session.open_round(object(), "round001", account_id="user1")
	base = parse_broadcast_pgn(pgn("1. e4 {[%clk 0:04:59]} e5 {[%clk 0:04:58]}"))
	continued = parse_broadcast_pgn(
		pgn("1. e4 {[%clk 0:04:59]} e5 {[%clk 0:04:58]} 2. Nf3 {[%clk 0:04:57]}")
	)
	session.apply_confirmed_game(base)
	session.apply_stream_events((SimpleNamespace(kind="game", game=continued),), generation=1)
	assert session.clock_reading("game0001").freshness is ClockFreshness.ESTIMATED

	session.apply_stream_events((SimpleNamespace(kind="game", game=corrected),), generation=1)
	scheduler.fire()
	executor.run_next()
	reading = session.clock_reading("game0001")

	assert session.snapshot().games["game0001"].uci_moves == ("d2d4",)
	assert reading.active_color == "black"
	assert reading.history_ply == 3
	assert reading.freshness is ClockFreshness.STALE
	assert reading.state is ClockState.STALE
	assert (reading.white_ms, reading.black_ms) == (297_000, 298_000)


def test_authoritative_terminal_correction_finishes_the_existing_clock() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import parse_broadcast_pgn

	services: list[FakeService] = []
	executor = FakeExecutor()
	scheduler = FakeScheduler()
	url = "https://lichess.org/broadcast/event/round001/game0001"
	def pgn(result: str, moves: str) -> str:
		return (
			f'[Event "Round"]\n[GameURL "{url}"]\n[White "A"]\n[Black "B"]\n[Result "{result}"]\n\n'
			f"{moves} {result}\n"
		)

	corrected = parse_broadcast_pgn(pgn("1-0", "1. d4"))
	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		pgn_loader=lambda *_args: (corrected,),
		executor=executor,
		scheduler=scheduler,
		clock=lambda: 10.0,
	)
	session.open_round(object(), "round001", account_id="user1")
	base = parse_broadcast_pgn(pgn("*", "1. e4 {[%clk 0:04:59]} e5 {[%clk 0:04:58]}"))
	continued = parse_broadcast_pgn(
		pgn("*", "1. e4 {[%clk 0:04:59]} e5 {[%clk 0:04:58]} 2. Nf3 {[%clk 0:04:57]}")
	)
	session.apply_confirmed_game(base)
	session.apply_stream_events((SimpleNamespace(kind="game", game=continued),), generation=1)
	session.apply_stream_events((SimpleNamespace(kind="game", game=corrected),), generation=1)
	scheduler.fire()
	executor.run_next()

	reading = session.clock_reading("game0001")
	assert session.snapshot().games["game0001"].result == "1-0"
	assert reading.state is ClockState.COMPLETED
	assert reading.active_color == "black"
	assert reading.white_ms == 297_000
	assert reading.black_ms == 298_000


def test_delayed_correction_cannot_overwrite_a_newer_confirmed_continuation() -> None:
	services: list[FakeService] = []
	executor = FakeExecutor()
	scheduler = FakeScheduler()
	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		pgn_loader=lambda *_args: (make_game("game0001", ("d2d4",)),),
		executor=executor,
		scheduler=scheduler,
	)
	session.open_round(object(), "round001", account_id="user1")
	session.apply_confirmed_game(make_game("game0001", ("e2e4",)))
	session.apply_stream_events(
		(SimpleNamespace(kind="game", game=make_game("game0001", ("d2d4",))),),
		generation=1,
	)
	scheduler.fire()
	task, complete = executor.jobs.pop(0)
	confirmed = task()
	session.apply_stream_events(
		(SimpleNamespace(kind="game", game=make_game("game0001", ("e2e4", "e7e5"))),),
		generation=1,
	)
	complete(confirmed, None)

	assert session.snapshot().games["game0001"].uci_moves == ("e2e4", "e7e5")


def test_resync_cooldown_schedules_pending_work_without_another_event() -> None:
	services: list[FakeService] = []
	executor = FakeExecutor()
	scheduler = FakeScheduler()
	now = [50.0]
	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		pgn_loader=lambda *_args: (make_game("game0001", ("d2d4",)),),
		executor=executor,
		scheduler=scheduler,
		clock=lambda: now[0],
		resync_cooldown=2.0,
	)
	session.open_round(object(), "round001", account_id="user1")
	session.apply_confirmed_game(make_game("game0001", ("e2e4",)))
	session.apply_stream_events(
		(SimpleNamespace(kind="game", game=make_game("game0001", ("d2d4",))),),
		generation=1,
	)
	scheduler.fire()
	executor.run_next()
	session.apply_stream_events(
		(SimpleNamespace(kind="game", game=make_game("game0001", ("c2c4",))),),
		generation=1,
	)

	assert len(scheduler.jobs) == 1
	assert scheduler.jobs[0][0] == 2.0
	now[0] = 52.0
	scheduler.fire()
	assert len(executor.jobs) == 1


def test_failed_resync_preserves_last_confirmed_game() -> None:
	services: list[FakeService] = []
	executor = FakeExecutor()
	scheduler = FakeScheduler()
	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		pgn_loader=lambda *_args: (),
		executor=executor,
		scheduler=scheduler,
	)
	session.open_round(object(), "round001", account_id="user1")
	confirmed = session.apply_confirmed_game(make_game("game0001", ("e2e4",)))
	session.apply_stream_events(
		(SimpleNamespace(kind="game", game=make_game("game0001", ("d2d4",))),),
		generation=1,
	)
	scheduler.fire()
	executor.fail_next(RuntimeError("network unavailable"))

	assert session.snapshot().games["game0001"] == confirmed


def test_close_cancels_pending_correction_timer() -> None:
	services: list[FakeService] = []
	executor = FakeExecutor()
	scheduler = FakeScheduler()
	session = BroadcastRoundSession(
		lambda client, round_id: _new_service(services, client, round_id),
		pgn_loader=lambda *_args: (),
		executor=executor,
		scheduler=scheduler,
	)
	session.open_round(object(), "round001", account_id="user1")
	session.apply_confirmed_game(make_game("game0001", ("e2e4",)))
	session.apply_stream_events(
		(SimpleNamespace(kind="game", game=make_game("game0001", ("d2d4",))),),
		generation=1,
	)
	session.close()

	assert scheduler.jobs[0][2] is True
