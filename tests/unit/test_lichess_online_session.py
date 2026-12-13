from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import (
	OnlineGamePositionSource,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core import board as chess_board
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import (
	BoardState,
	resolve_move_notation,
)
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessHTTPError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.models import (
	MoveSubmissionState,
	OnlineSessionState,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.online_session import (
	AccountListRefreshCoordinator,
	AccountRefreshFence,
	OnlineGameSession,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import (
	Capability,
	GameContext,
	PolicyError,
)


class FakeAPI:
	def __init__(self, error=None):
		self.calls = []
		self.error = error

	def post(self, path):
		self.calls.append(path)
		if self.error:
			raise self.error
		return b''


def test_account_refresh_fence_rejects_responses_superseded_by_events_or_newer_requests() -> None:
	fence = AccountRefreshFence()
	controller = ChessController()
	started_before_game_start = fence.begin()
	fence.note_activity()
	assert fence.accepts(started_before_game_start) is False
	controller.register_active_competitive_game("game-1")
	if fence.accepts(started_before_game_start):
		controller.reconcile_active_competitive_games(())
	assert controller.active_competitive_game_ids == frozenset({"game-1"})
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False

	fresh_after_game_start = fence.begin()
	assert fence.accepts(fresh_after_game_start) is True

	older_request = fence.begin()
	newer_request = fence.begin()
	assert fence.accepts(older_request) is False
	assert fence.accepts(newer_request) is True


def test_account_list_refresh_coordinator_coalesces_bursts_and_preserves_forced_refresh() -> None:
	coordinator = AccountListRefreshCoordinator()
	assert coordinator.request(force_challenges=False) is True
	assert coordinator.request(force_challenges=False) is False
	assert coordinator.request(force_challenges=True) is False
	assert coordinator.request(force_challenges=False) is False
	follow_up_force = coordinator.complete()
	assert follow_up_force is True
	assert coordinator.request(force_challenges=follow_up_force) is True
	assert coordinator.request(force_challenges=False) is False
	assert coordinator.complete() is False
	assert coordinator.request(force_challenges=False) is True
	assert coordinator.complete() is None


def game_full(variant: str = "standard") -> dict:
	return {
		"type": "gameFull",
		"id": "game-1",
		"rated": True,
		"variant": {"key": variant},
		"clock": {"initial": 300_000, "increment": 2_000},
		"white": {"id": "me", "name": "Local"},
		"black": {"id": "opponent", "name": "Other"},
		"state": {"moves": "", "wtime": 300000, "btime": 300000, "status": "started"},
	}


def test_board_api_uses_increment_as_metadata_without_adding_it_to_server_time() -> None:
	now = [10.0]
	session = OnlineGameSession(FakeAPI(), "me", monotonic=lambda: now[0])
	event = game_full()
	event["clock"] = {"initial": 1_800_000, "increment": 30_000}
	event["state"].update(wtime=1_800_000, btime=1_800_000)
	session.apply_event(event)
	session.apply_event({
		"type": "gameState", "moves": "e2e4", "status": "started", "wtime": 1_825_000, "btime": 1_800_000,
		"winc": 30_000, "binc": 30_000,
	})
	now[0] = 15.0
	reading = session.clock.current_reading()
	assert session.snapshot.increment_seconds == 30
	assert (reading.white_ms, reading.black_ms, reading.active_color) == (1_825_000, 1_795_000, "black")


def test_server_game_events_rebuild_authoritative_position_and_confirm_pending_move() -> None:
	api = FakeAPI()
	clock = [100.0]
	controller = ChessController()
	session = OnlineGameSession(api, "me", controller, monotonic=lambda: clock[0])
	session.apply_event(game_full())
	assert session.snapshot.fen.endswith(" w KQkq - 0 1")
	assert controller.fen.endswith(" w KQkq - 0 1")
	pending = session.submit_move("e2e4")
	assert pending.state is MoveSubmissionState.PENDING_CONFIRMATION
	assert session.snapshot.moves == ()
	assert api.calls == ["/api/board/game/game-1/move/e2e4"]
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	assert session.snapshot.moves == ("e2e4",)
	assert session.pending_move.state is MoveSubmissionState.CONFIRMED
	assert controller.fen.endswith(" w KQkq - 0 1")
	controller.begin_online_game("game-1")
	controller.apply_online_snapshot(session.snapshot)
	assert controller.fen == session.snapshot.fen
	assert controller.last_move.uci == "e2e4"
	clock[0] += 3
	assert session.clock.remaining_black == pytest.approx(297.0)
	assert session.state is OnlineSessionState.PLAYING


def test_terminal_event_without_clock_values_freezes_last_online_reading() -> None:
	clock = [100.0]
	session = OnlineGameSession(FakeAPI(), "me", monotonic=lambda: clock[0])
	session.apply_event(game_full())
	clock[0] += 5
	before_finish = session.clock.current_reading()
	session.apply_event({"type": "gameState", "moves": "", "status": "aborted"})
	frozen = session.clock.current_reading()
	clock[0] += 60

	assert frozen is not None
	assert frozen.state.value == "completed"
	assert session.clock.current_reading().white_ms == frozen.white_ms
	assert session.snapshot.status == "aborted"
	assert before_finish.white_ms < 300_000


def test_online_clock_becomes_stale_on_reconnect_and_fresh_on_new_measurement() -> None:
	clock = [100.0]
	session = OnlineGameSession(FakeAPI(), "me", monotonic=lambda: clock[0])
	session.apply_event(game_full())
	session.mark_reconnecting()
	assert session.clock.current_reading().freshness.value == "stale"

	clock[0] += 2
	session.apply_event({"type": "gameState", "moves": "", "wtime": 298000, "btime": 300000, "status": "started"})
	reading = session.clock.current_reading()
	assert reading.freshness.value == "fresh"
	assert reading.white_ms == 298_000


def test_identical_online_clock_event_does_not_restart_local_countdown() -> None:
	clock = [100.0]
	session = OnlineGameSession(FakeAPI(), "me", monotonic=lambda: clock[0])
	session.apply_event(game_full())
	clock[0] += 4
	session.apply_event({"type": "gameState", "moves": "", "wtime": 300000, "btime": 300000, "status": "started"})
	clock[0] += 2

	assert session.clock.current_reading().white_ms == 294_000


def test_online_game_state_applies_only_new_moves_to_the_cached_board(monkeypatch) -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	session.apply_event(game_full())
	pushes = []
	original_push_uci = chess_board.chess.Board.push_uci

	def count_push(board, uci):
		pushes.append(uci)
		return original_push_uci(board, uci)

	monkeypatch.setattr(chess_board.chess.Board, "push_uci", count_push)
	session.apply_event(
		{"type": "gameState", "moves": "e2e4 e7e5 g1f3", "wtime": 290000, "btime": 290000, "status": "started"}
	)
	assert pushes == ["e2e4", "e7e5", "g1f3"]

	pushes.clear()
	session.apply_event(
		{
			"type": "gameState",
			"moves": "e2e4 e7e5 g1f3 b8c6",
			"wtime": 289000,
			"btime": 290000,
			"status": "started",
		}
	)

	assert pushes == ["b8c6"]
	expected = chess_board.chess.Board()
	for uci in ("e2e4", "e7e5", "g1f3", "b8c6"):
		expected.push_uci(uci)
	assert session.snapshot.fen == expected.fen()
	assert session._board.move_stack == expected.move_stack


def test_invalid_appended_server_move_keeps_board_snapshot_and_clock_unchanged() -> None:
	controller = ChessController()
	session = OnlineGameSession(FakeAPI(), "me", controller)
	session.apply_event(game_full())
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	previous_snapshot = session.snapshot
	previous_fen = session._board.fen()
	previous_clock = session.clock.reading

	with pytest.raises(ValueError, match="invalid server move list"):
		session.apply_event(
			{"type": "gameState", "moves": "e2e4 not-a-uci", "wtime": 1000, "btime": 2000, "status": "started"}
		)

	assert session.snapshot == previous_snapshot
	assert session._board.fen() == previous_fen
	assert session.clock.reading == previous_clock


def test_shorter_or_non_prefix_server_history_is_rejected_without_changing_state() -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	session.apply_event(game_full())
	session.apply_event(
		{"type": "gameState", "moves": "e2e4 e7e5", "wtime": 290000, "btime": 290000, "status": "started"}
	)
	previous_snapshot = session.snapshot
	previous_fen = session._board.fen()
	previous_clock = session.clock.reading

	assert session.apply_event(
		{"type": "gameState", "moves": "e2e4", "wtime": 1000, "btime": 1000, "status": "started"}
	) is False
	assert session.apply_event(
		{"type": "gameState", "moves": "d2d4 d7d5", "wtime": 1000, "btime": 1000, "status": "started"}
	) is False
	assert session.snapshot == previous_snapshot
	assert session._board.fen() == previous_fen
	assert session.clock.reading == previous_clock


def test_lowercase_san_command_move_is_submitted_to_online_session_once() -> None:
	api = FakeAPI()
	session = OnlineGameSession(api, "me", ChessController())
	session.apply_event(game_full())
	move = resolve_move_notation(BoardState(session.snapshot.fen).board, "nf3")

	pending = session.submit_move(move.uci())

	assert pending.uci == "g1f3"
	assert len(api.calls) == 1
	assert api.calls == ["/api/board/game/game-1/move/g1f3"]


def test_online_move_submission_rejects_a_superseded_server_revision() -> None:
	session = OnlineGameSession(FakeAPI(), "me")
	session.apply_event(game_full())
	old_revision = session.snapshot.revision
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})

	with pytest.raises(ValueError, match="position changed"):
		session.submit_move("e7e5", expected_revision=old_revision)


def test_timeout_keeps_move_pending_and_does_not_retry_blindly() -> None:
	api = FakeAPI(TimeoutError("response lost"))
	session = OnlineGameSession(api, "me", ChessController())
	session.apply_event(game_full())
	pending = session.submit_move("e2e4")
	assert pending.state is MoveSubmissionState.PENDING_CONFIRMATION
	assert len(api.calls) == 1
	assert pending.request_id


def test_stream_confirmation_before_http_response_cannot_regress_pending_state() -> None:
	started = threading.Event()
	release = threading.Event()

	class BlockingAPI(FakeAPI):
		def post(self, path):
			self.calls.append(path)
			started.set()
			assert release.wait(2)
			return b""

	api = BlockingAPI()
	controller = ChessController()
	session = OnlineGameSession(api, "me", controller)
	session.apply_event(game_full())
	with ThreadPoolExecutor(max_workers=1) as executor:
		future = executor.submit(session.submit_move, "e2e4")
		assert started.wait(1)
		session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
		request_id = session.pending_move.request_id
		assert session.pending_move.state is MoveSubmissionState.CONFIRMED
		release.set()
		returned = future.result(timeout=2)

	assert returned.request_id == request_id
	assert returned.state is MoveSubmissionState.CONFIRMED


def test_server_confirmation_wins_over_late_http_rejection() -> None:
	class ConfirmThenRejectAPI(FakeAPI):
		session = None

		def post(self, path):
			self.calls.append(path)
			self.session.apply_event(
				{"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"}
			)
			raise LichessHTTPError(400)

	api = ConfirmThenRejectAPI()
	session = OnlineGameSession(api, "me", ChessController())
	api.session = session
	session.apply_event(game_full())
	pending = session.submit_move("e2e4")
	assert pending.state is MoveSubmissionState.CONFIRMED


def test_server_http_5xx_keeps_move_pending_for_stream_reconciliation() -> None:
	api = FakeAPI(LichessHTTPError(500))
	session = OnlineGameSession(api, "me", ChessController())
	session.apply_event(game_full())
	pending = session.submit_move("e2e4")
	assert pending.state is MoveSubmissionState.PENDING_CONFIRMATION
	assert session.pending_move.request_id == pending.request_id
	assert len(api.calls) == 1


def test_session_stream_event_does_not_mutate_controller_before_ui_apply() -> None:
	controller = ChessController()
	session = OnlineGameSession(FakeAPI(), "me", controller)
	session.apply_event(game_full())
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})

	assert controller.mode.value == "offlineBoard"
	assert controller.context is GameContext.OFFLINE_ANALYSIS
	assert controller.fen.endswith(" w KQkq - 0 1")

	controller.begin_online_game("game-1")
	assert controller.apply_online_snapshot(session.snapshot) is True
	assert controller.fen == session.snapshot.fen
	assert controller.board.board.move_stack


def test_controller_rejects_stale_online_snapshot_revisions() -> None:
	controller = ChessController()
	controller.begin_online_game("game-1")
	session = OnlineGameSession(FakeAPI(), "me", controller)
	session.apply_event(game_full())
	first = session.snapshot
	assert controller.apply_online_snapshot(first) is True
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	second = session.snapshot
	assert controller.apply_online_snapshot(second) is True
	assert controller.apply_online_snapshot(first) is False
	assert controller.fen == second.fen


def test_online_clock_only_snapshot_keeps_board_identity_and_does_not_notify_position() -> None:
	controller = ChessController()
	controller.begin_online_game("game-1")
	session = OnlineGameSession(FakeAPI(), "me", controller)
	session.apply_event(game_full())
	assert controller.apply_online_snapshot(session.snapshot) is True
	notifications = []
	controller.subscribe_position_changes(lambda: notifications.append(controller.fen))
	board = controller.board
	first = session.snapshot
	session.apply_event(
		{"type": "gameState", "moves": "", "wtime": 299000, "btime": 298000, "status": "started"}
	)
	assert session.snapshot.revision > first.revision
	assert controller.apply_online_snapshot(session.snapshot) is True
	assert controller.board is board
	assert notifications == []

	session.apply_event(
		{"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 298000, "status": "started"}
	)
	assert controller.apply_online_snapshot(session.snapshot) is True
	assert controller.fen == session.snapshot.fen
	assert notifications == [session.snapshot.fen]


def test_online_metadata_snapshot_does_not_notify_position_change_or_clear_selection() -> None:
	controller = ChessController()
	controller.begin_online_game("game-1")
	session = OnlineGameSession(FakeAPI(), "me", controller)
	session.apply_event(game_full())
	controller.apply_online_snapshot(session.snapshot)
	changes = []
	controller.subscribe_position_changes(lambda: changes.append(controller.fen))
	controller.select_move_origin("e2")
	selection = controller.move_origin

	session.apply_event({"type": "gameState", "moves": "", "wtime": 299000, "btime": 300000, "status": "started"})
	assert controller.apply_online_snapshot(session.snapshot) is True

	assert controller.fen == session.snapshot.fen
	assert controller.move_origin == selection == "e2"
	assert changes == []


def test_online_new_move_notifies_position_change_once() -> None:
	controller = ChessController()
	controller.begin_online_game("game-1")
	session = OnlineGameSession(FakeAPI(), "me", controller)
	session.apply_event(game_full())
	controller.apply_online_snapshot(session.snapshot)
	changes = []
	controller.subscribe_position_changes(lambda: changes.append(controller.fen))

	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	assert controller.apply_online_snapshot(session.snapshot) is True

	assert changes == [session.snapshot.fen]


def test_reconnected_game_full_keeps_revisions_monotonic_for_controller() -> None:
	controller = ChessController()
	controller.begin_online_game("game-1")
	session = OnlineGameSession(FakeAPI(), "me", controller)
	session.apply_event(game_full())
	controller.apply_online_snapshot(session.snapshot)
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	first_connection_snapshot = session.snapshot
	assert controller.apply_online_snapshot(first_connection_snapshot) is True

	reconnected = game_full()
	reconnected["state"].update(moves="e2e4", wtime=298000, btime=300000)
	assert session.apply_event(reconnected) is True
	reconnected_snapshot = session.snapshot
	assert reconnected_snapshot.revision > first_connection_snapshot.revision
	assert controller.apply_online_snapshot(reconnected_snapshot) is True
	assert controller.fen == reconnected_snapshot.fen


def test_invalid_reconnect_full_state_preserves_the_previous_authoritative_game() -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	session.apply_event(game_full())
	session.apply_event(
		{"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"}
	)
	previous_snapshot = session.snapshot
	previous_fen = session._board.fen()
	previous_moves = tuple(session._board.move_stack)
	previous_clock = session.clock.reading
	bad_reconnect = game_full()
	bad_reconnect["state"].update(moves="e2e4 not-a-uci", wtime=1000, btime=1000)

	with pytest.raises(ValueError, match="invalid server move list"):
		session.apply_event(bad_reconnect)

	assert session.snapshot == previous_snapshot
	assert session._board.fen() == previous_fen
	assert tuple(session._board.move_stack) == previous_moves
	assert session.clock.reading == previous_clock


def test_online_source_is_the_only_history_cursor_while_controller_renders_its_position() -> None:
	controller = ChessController()
	controller.begin_online_game("game-1")
	session = OnlineGameSession(FakeAPI(), "me", controller)
	session.apply_event(game_full())
	source = OnlineGamePositionSource(session, game_id="game-1")
	controller.apply_online_snapshot(session.snapshot, displayed_fen=source.current_position.fen)
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	controller.apply_online_snapshot(session.snapshot, displayed_fen=source.current_position.fen)
	assert source.previous_position() is True
	controller.set_online_position(source.current_position.fen)
	historical_fen = controller.fen
	assert source.history_state.following_live is False
	assert source.history_state.current_index == 0
	assert source.move_at(1).san == "e4"
	assert controller.previous_move() is None

	session.apply_event({"type": "gameState", "moves": "e2e4 e7e5", "wtime": 299000, "btime": 299000, "status": "started"})
	controller.apply_online_snapshot(session.snapshot, displayed_fen=source.current_position.fen)
	assert controller.fen == historical_fen
	assert source.next_position() is True
	controller.set_online_position(source.current_position.fen)
	assert source.history_state.following_live is False
	assert source.history_state.current_index == 1
	assert source.next_position() is True
	controller.set_online_position(source.current_position.fen)
	assert source.history_state.following_live is False
	assert source.history_state.current_index == 2
	assert source.return_to_live() is True
	controller.set_online_position(source.current_position.fen)
	assert source.history_state.following_live is True
	assert controller.fen == session.snapshot.fen
	source.close()


def test_online_source_projects_a_queued_snapshot_with_its_own_history_revision() -> None:
	controller = ChessController()
	controller.begin_online_game("game-1")
	session = OnlineGameSession(FakeAPI(), "me", controller)
	session.apply_event(game_full())
	source = OnlineGamePositionSource(session, game_id="game-1")
	assert controller.apply_online_snapshot(session.snapshot, displayed_fen=source.current_position.fen)

	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	first = session.snapshot
	session.apply_event({"type": "gameState", "moves": "e2e4 e7e5", "wtime": 299000, "btime": 299000, "status": "started"})
	latest = session.snapshot
	assert source.current_position.fen == latest.fen
	with pytest.raises(ValueError, match="not in the confirmed server history"):
		controller.apply_online_snapshot(first, displayed_fen=source.current_position.fen)

	display_for = getattr(source, "displayed_fen_for", None)
	assert callable(display_for), "online source must project history against the consumed snapshot"
	first_display = display_for(first)
	assert first_display == first.fen
	assert controller.apply_online_snapshot(first, displayed_fen=first_display) is True
	assert controller.fen == first.fen
	assert controller.apply_online_snapshot(latest, displayed_fen=display_for(latest)) is True
	assert controller.fen == latest.fen

	assert source.previous_position() is True
	session.apply_event({"type": "gameState", "moves": "e2e4 e7e5 g1f3", "wtime": 298000, "btime": 299000, "status": "started"})
	newer = session.snapshot
	assert display_for(newer) == first.fen
	assert controller.apply_online_snapshot(newer, displayed_fen=display_for(newer)) is True
	assert controller.fen == first.fen
	source.close()


def test_online_authoritative_move_stack_preserves_capture_details() -> None:
	controller = ChessController()
	controller.begin_online_game("game-1")
	session = OnlineGameSession(FakeAPI(), "me", controller)
	session.apply_event(game_full())
	session.apply_event(
		{"type": "gameState", "moves": "e2e4 d7d5 e4d5", "status": "started", "wtime": 290000, "btime": 290000}
	)
	assert controller.apply_online_snapshot(session.snapshot) is True
	assert controller.last_move.san == "exd5"
	assert controller.last_move.captured_piece == "black pawn"


def test_nonstandard_variant_is_rejected_before_position_is_created() -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	with pytest.raises(ValueError, match="standard"):
		session.apply_event(game_full("atomic"))
	assert session.snapshot is None


def test_standard_game_without_a_realtime_clock_can_be_resumed() -> None:
	event = game_full()
	event["clock"] = None
	state = event["state"]
	state.pop("wtime")
	state.pop("btime")
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	assert session.apply_event(event) is True
	assert session.snapshot.status == "started"
	assert session.clock.remaining_white is None


def test_replayed_stale_game_full_does_not_roll_back_authoritative_moves() -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	full = game_full()
	session.apply_event(full)
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	assert session.apply_event(full) is False
	assert session.snapshot.moves == ("e2e4",)


def test_new_connection_game_full_may_roll_back_authoritative_history() -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	session.apply_event(game_full())
	session.apply_event(
		{"type": "gameState", "moves": "e2e4 e7e5", "wtime": 299000, "btime": 299000, "status": "started"}
	)
	previous = session.snapshot

	session.begin_connection()
	reconnected = game_full()
	reconnected["state"].update(moves="e2e4", wtime=298000, btime=299000)

	assert session.apply_event(reconnected) is True
	snapshot = session.snapshot
	assert snapshot.moves == ("e2e4",)
	assert snapshot.fen == "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
	assert previous is not None and snapshot.revision > previous.revision


def test_rollback_rejects_pending_move_that_no_longer_applies() -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	session.apply_event(game_full())
	session.apply_event(
		{"type": "gameState", "moves": "e2e4 e7e5", "wtime": 299000, "btime": 299000, "status": "started"}
	)
	assert session.submit_move("g1f3").state is MoveSubmissionState.PENDING_CONFIRMATION

	session.begin_connection()
	rollback = game_full()
	rollback["state"].update(moves="e2e4", wtime=298000, btime=299000)

	assert session.apply_event(rollback) is True
	assert session.pending_move is not None
	assert session.pending_move.state is MoveSubmissionState.REJECTED


def test_divergent_game_full_without_a_new_connection_is_still_rejected() -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	session.apply_event(game_full())
	session.apply_event(
		{"type": "gameState", "moves": "e2e4 e7e5", "wtime": 299000, "btime": 299000, "status": "started"}
	)
	divergent = game_full()
	divergent["state"].update(moves="d2d4", wtime=298000, btime=299000)

	assert session.apply_event(divergent) is False
	assert session.snapshot.moves == ("e2e4", "e7e5")


def test_terminal_and_closed_sessions_reject_late_stream_events() -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	session.apply_event(game_full())
	terminal = {"type": "gameState", "moves": "e2e4", "wtime": 0, "btime": 300000, "status": "resign", "winner": "black"}
	assert session.apply_event(terminal) is True
	terminal_snapshot = session.snapshot
	assert session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 100, "btime": 300000, "status": "started"}) is False
	assert session.snapshot == terminal_snapshot
	session.close()
	assert session.apply_event({"type": "gameState", "moves": "e2e4 e7e5", "status": "started"}) is False
	assert session.state is OnlineSessionState.CLOSED
	assert session.snapshot == terminal_snapshot


def test_finalizing_session_rejects_nonterminal_updates_but_accepts_terminal_snapshot() -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	session.apply_event(game_full())
	last_confirmed = session.snapshot
	session.mark_finalizing()
	assert session.state is OnlineSessionState.FINALIZING
	assert session.apply_event(
		{"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"}
	) is False
	assert session.snapshot == last_confirmed
	session.mark_error()
	session.mark_reconnecting()
	session.begin_connection()
	assert session.apply_event(
		{"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"}
	) is False
	assert session.apply_event(
		{"type": "gameState", "moves": "e2e4", "wtime": 0, "btime": 300000, "status": "resign", "winner": "black"}
	) is True
	assert session.state is OnlineSessionState.COMPLETED


def test_finalizing_before_first_position_keeps_connection_open_but_fences_moves() -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	session.mark_finalizing()
	assert session.state is OnlineSessionState.FINALIZING
	assert session.snapshot is None
	assert session.apply_event(game_full()) is True
	assert session.snapshot is not None
	assert session.state is OnlineSessionState.FINALIZING
	with pytest.raises(ValueError, match="No active online game"):
		session.submit_move("e2e4")
	assert session.apply_event({
		"type": "gameState", "moves": "", "wtime": 300000, "btime": 300000,
		"status": "resign", "winner": "black",
	}) is True
	assert session.state is OnlineSessionState.COMPLETED


def test_game_session_locks_engine_capabilities_until_server_completion() -> None:
	controller = ChessController()
	session = OnlineGameSession(FakeAPI(), "me", chess_controller=controller)
	controller.begin_online_game("game-1")
	session.apply_event(game_full())
	assert controller.context is GameContext.ACTIVE_COMPETITIVE_GAME
	assert controller.mode.value == "onlineGame"
	assert controller.fen.endswith(" w KQkq - 0 1")
	assert controller.apply_online_snapshot(session.snapshot) is True
	assert controller.fen == session.snapshot.fen
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False
	with pytest.raises(PolicyError):
		controller.set_context(GameContext.OFFLINE_ANALYSIS)
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "resign", "winner": "black"})
	assert controller.fen.endswith(" w KQkq - 0 1")
	assert controller.apply_online_snapshot(session.snapshot) is True
	controller.finish_online_game("game-1", "resign")
	assert controller.fen == session.snapshot.fen
	assert controller.context is GameContext.COMPLETED_GAME_REVIEW
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is True
	assert session.apply_event(game_full()) is False
	assert session.state is OnlineSessionState.COMPLETED
	assert controller.context is GameContext.COMPLETED_GAME_REVIEW


def test_game_actions_use_supported_draw_and_confirmed_destructive_endpoints() -> None:
	api = FakeAPI()
	session = OnlineGameSession(api, "me", ChessController())
	session.apply_event(game_full())
	session.offer_draw()
	session.apply_event({"type": "gameState", "moves": "", "wtime": 300000, "btime": 300000, "status": "started", "bdraw": True})
	session.accept_draw()
	session.decline_draw()
	with pytest.raises(ValueError, match="confirm"):
		session.resign(confirm=False)
	session.resign(confirm=True)
	assert api.calls == [
		"/api/board/game/game-1/draw/yes",
		"/api/board/game/game-1/draw/yes",
		"/api/board/game/game-1/draw/no",
		"/api/board/game/game-1/resign",
	]


def test_online_real_move_is_allowed_while_account_has_competitive_activity():
	api = FakeAPI()
	controller = ChessController()
	controller.policy_service.register_active_competitive_game("game-1")
	session = OnlineGameSession(api, "me", controller)
	session.apply_event(game_full())

	pending = session.submit_move("e2e4")

	assert pending.uci == "e2e4"
	assert api.calls == ["/api/board/game/game-1/move/e2e4"]

def test_takeback_offers_accept_decline_and_claims_use_documented_paths() -> None:
	api = FakeAPI()
	session = OnlineGameSession(api, "me")
	session.apply_event(game_full())
	session.apply_event({
		"type": "gameState", "moves": "", "status": "started",
		"wtime": 300000, "btime": 300000, "btakeback": True,
	})
	assert session.snapshot.takeback_offered_by == "black"
	with pytest.raises(ValueError, match="accept or decline"):
		session.request_takeback()
	session.accept_takeback()
	assert api.calls[-1] == "/api/board/game/game-1/takeback/yes"

	declining_api = FakeAPI()
	declining = OnlineGameSession(declining_api, "me")
	declining.apply_event(game_full())
	declining.apply_event({
		"type": "gameState", "moves": "", "status": "started",
		"wtime": 300000, "btime": 300000, "btakeback": True,
	})
	declining.decline_takeback()
	assert declining_api.calls[-1] == "/api/board/game/game-1/takeback/no"

	requesting_api = FakeAPI()
	requesting = OnlineGameSession(requesting_api, "me")
	requesting.apply_event(game_full())
	requesting.request_takeback()
	assert requesting_api.calls[-1] == "/api/board/game/game-1/takeback/yes"


def test_opponent_gone_enables_claim_actions_only_after_the_event() -> None:
	api = FakeAPI()
	session = OnlineGameSession(api, "me")
	session.apply_event(game_full())
	with pytest.raises(ValueError, match="opponent gone"):
		session.claim_victory()
	session.apply_event({"type": "opponentGone", "gone": True, "claimWinInSeconds": 10})
	assert session.snapshot.opponent_gone is True
	assert session.snapshot.opponent_gone_claim_seconds == 10
	session.claim_victory()
	session.claim_draw()
	assert api.calls[-2:] == [
		"/api/board/game/game-1/claim-victory",
		"/api/board/game/game-1/claim-draw",
	]
