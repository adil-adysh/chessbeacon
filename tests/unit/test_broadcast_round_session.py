from __future__ import annotations

from dataclasses import dataclass, field, replace
from types import SimpleNamespace

from globalPlugins.accessibleLichess.accessible_lichess.application.clock_models import (
	ClockFreshness,
	ClockSource,
	ClockState,
)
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


def test_broadcast_clock_ticks_after_new_move_but_initial_snapshot_is_not_assumed_running() -> None:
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

	reading = session.clock_reading("game0001")
	assert reading.source is ClockSource.OFFICIAL_BROADCAST
	assert reading.state is ClockState.WAITING
	assert reading.freshness is ClockFreshness.RETAINED

	now[0] += 5
	continued = __import__("dataclasses").replace(
		initial,
		uci_moves=("e2e4", "e7e5"),
		white_clock_centiseconds=99_000,
		black_clock_centiseconds=48_000,
		revision=2,
	)
	session.apply_stream_events((SimpleNamespace(kind="game", game=continued),), generation=1)
	now[0] += 5

	reading = session.clock_reading("game0001")
	assert reading.state is ClockState.ESTIMATED
	assert reading.freshness is ClockFreshness.ESTIMATED
	assert reading.active_color == "black"
	assert reading.white_ms == 990_000
	assert reading.black_ms == 475_000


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
	assert session.clock_reading("game0002").state is ClockState.WAITING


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
