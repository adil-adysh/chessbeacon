from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
	InteractionMode,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import (
	OnlineGamePositionSource,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import (
	WorkspaceSourceBinding,
)
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import AppMode, ChessController
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessHTTPError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.models import MoveSubmissionState
from globalPlugins.accessibleLichess.accessible_lichess.lichess.online_session import OnlineGameSession
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import Capability, GameContext

from tests.support.headless_workspace import HeadlessWorkspaceHarness


class _OnlineAPI:
	def __init__(self) -> None:
		self.calls: list[str] = []
		self.reject_next_move = False

	def post(self, path: str) -> bytes:
		self.calls.append(path)
		if self.reject_next_move:
			self.reject_next_move = False
			raise LichessHTTPError(400)
		return b""


def _game_full(game_id: str) -> dict:
	return {
		"type": "gameFull",
		"id": game_id,
		"rated": True,
		"variant": {"key": "standard"},
		"clock": {"initial": 300_000, "increment": 0},
		"white": {"id": "me", "name": "Local"},
		"black": {"id": "opponent", "name": "Other"},
		"state": {
			"moves": "",
			"wtime": 300_000,
			"btime": 300_000,
			"status": "started",
		},
	}


def _game_state(moves: str, *, status: str = "started", winner: str | None = None) -> dict:
	return {
		"type": "gameState",
		"moves": moves,
		"wtime": 299_000,
		"btime": 298_000,
		"status": status,
		"winner": winner,
	}


def test_online_queued_snapshots_reconnect_rejection_and_source_replacement() -> None:
	api = _OnlineAPI()
	controller = ChessController()
	controller.begin_online_game("online001")
	session = OnlineGameSession(api, "me", controller, monotonic=lambda: 100.0)
	assert session.apply_event(_game_full("online001"))
	initial = session.snapshot
	assert initial is not None

	mode: dict[str, InteractionMode] = {"value": InteractionMode.VIEW}
	source = OnlineGamePositionSource(
		session,
		game_id="online001",
		interaction_mode=lambda: mode["value"],
	)
	harness = HeadlessWorkspaceHarness(
		source,
		history_navigator=source,
		workspace_id="online-workspace",
		can_analyze=lambda: False,
		can_use_engine=lambda: False,
		can_play=lambda: True,
	)
	try:
		assert harness.workspace.snapshot().source_position.fen == initial.fen
		assert harness.workspace.snapshot().display_position.position.fen == initial.fen
		assert harness.dispatch_text("play").accepted
		mode["value"] = harness.analysis_modes.mode_state.mode

		pending = session.submit_move("e2e4")
		assert pending.state is MoveSubmissionState.PENDING_CONFIRMATION
		assert source.move_writable is False
		assert harness.workspace.snapshot().source_position.fen == initial.fen
		assert api.calls == ["/api/board/game/online001/move/e2e4"]

		assert session.apply_event(_game_state("e2e4"))
		assert session.pending_move is not None
		assert session.pending_move.state is MoveSubmissionState.CONFIRMED
		confirmed_e4 = session.snapshot
		assert confirmed_e4 is not None
		assert source.current_position.revision == confirmed_e4.revision

		assert session.apply_event(_game_state("e2e4 e7e5"))
		confirmed_e5 = session.snapshot
		assert confirmed_e5 is not None
		pending_followup = session.submit_move("g1f3")
		assert pending_followup.state is MoveSubmissionState.PENDING_CONFIRMATION
		assert session.apply_event(_game_state("e2e4 e7e5 g1f3"))
		assert session.pending_move is not None
		assert session.pending_move.state is MoveSubmissionState.CONFIRMED
		confirmed_nc6 = session.snapshot
		assert confirmed_nc6 is not None

		# The online poller pairs each queued snapshot with a FEN from that same history.
		queued_snapshots = (confirmed_e4, confirmed_e5, confirmed_nc6)
		for queued in queued_snapshots:
			displayed_fen = source.displayed_fen_for(queued)
			assert displayed_fen is not None
			assert displayed_fen == queued.fen
			assert controller.apply_online_snapshot(queued, displayed_fen=displayed_fen)
			assert controller.fen == displayed_fen

		assert source.previous_position()
		assert source.history_state.current_index == 2
		assert source.displayed_fen_for(confirmed_e4) is None
		pinned_fen = source.displayed_fen_for(confirmed_e5)
		assert pinned_fen is not None
		assert source.displayed_fen_for(confirmed_nc6) == pinned_fen
		assert harness.workspace.snapshot().source_position.fen == pinned_fen

		session.mark_reconnecting()
		session.begin_connection()
		reconnected = _game_full("online001")
		reconnected["state"].update(
			moves="e2e4 e7e5", wtime=297_000, btime=297_000
		)
		assert session.apply_event(reconnected)
		reconnect_snapshot = session.snapshot
		assert reconnect_snapshot is not None
		assert reconnect_snapshot.revision > confirmed_nc6.revision
		assert source.history_state.last_index == 2
		assert source.history_state.current_index == 2
		assert source.current_position.fen == reconnect_snapshot.fen
		displayed_fen = source.displayed_fen_for(reconnect_snapshot)
		assert displayed_fen == reconnect_snapshot.fen
		assert controller.apply_online_snapshot(reconnect_snapshot, displayed_fen=displayed_fen)
		assert controller.fen == reconnect_snapshot.fen

		assert source.return_to_live()
		before_rejected = harness.workspace.snapshot().source_position
		api.reject_next_move = True
		with pytest.raises(LichessHTTPError):
			source.submit_move("g1f3", before_rejected)
		assert session.pending_move is not None
		assert session.pending_move.state is MoveSubmissionState.REJECTED
		assert session.snapshot == reconnect_snapshot
		assert source.current_position.fen == reconnect_snapshot.fen
		assert harness.workspace.snapshot().source_position.fen == reconnect_snapshot.fen

		second_controller = ChessController()
		second_controller.begin_online_game("online002")
		second_session = OnlineGameSession(api, "me", second_controller, monotonic=lambda: 100.0)
		assert second_session.apply_event(_game_full("online002"))
		second_source = OnlineGamePositionSource(
			second_session,
			game_id="online002",
			interaction_mode=lambda: mode["value"],
		)
		binding = WorkspaceSourceBinding(
			second_source,
			history_navigator=second_source,
			move_submitter=second_source,
			default_mode_intent=InteractionMode.PLAY,
			play_ready=True,
		)
		harness.workspace.set_position_source(binding)
		source = second_source
		mode["value"] = harness.analysis_modes.mode_state.mode
		assert harness.workspace.snapshot().source_position.source_id == second_source.source_identity
		assert harness.workspace.snapshot().source_position.fen == second_session.snapshot.fen
		assert harness.workspace.snapshot().mode is InteractionMode.PLAY

		assert second_session.apply_event(_game_state("", status="aborted"))
		terminal = second_session.snapshot
		assert terminal is not None and terminal.status == "aborted"
		second_controller.register_active_competitive_game("another-game")
		assert second_source.policy_context is GameContext.ACTIVE_COMPETITIVE_GAME
		assert Capability.MOVE_SUBMISSION not in second_source.capabilities
		assert harness.workspace.snapshot().source_position.revision == terminal.revision
		workspace_event_count = len(harness.workspace_events)
		second_controller.finish_online_game("online002", "aborted")
		assert second_source.policy_context is GameContext.ACTIVE_COMPETITIVE_GAME
		second_controller.finish_online_game("another-game", "mate")
		assert second_source.policy_context is GameContext.COMPLETED_GAME_REVIEW
		harness.close()
		second_source.close()
		assert not second_session.apply_event(_game_state("", status="mate"))
		assert len(harness.workspace_events) == workspace_event_count + 1
		assert harness.workspace_events[-1].kind.value == "closed"
	finally:
		harness.close()
		source.close()


def test_account_finish_before_terminal_snapshot_and_retry_preserve_final_game() -> None:
	"""Account completion, stream recovery, and late events stay fenced to one game."""
	controller = ChessController()
	controller.begin_online_game("finish001")
	controller.register_active_competitive_game("other001")
	session = OnlineGameSession(_OnlineAPI(), "me", controller, monotonic=lambda: 100.0)
	assert session.apply_event(_game_full("finish001"))
	initial = session.snapshot
	assert initial is not None
	assert controller.apply_online_snapshot(initial)
	source = OnlineGamePositionSource(session, game_id="finish001")
	try:
		pending = session.submit_move("e2e4")
		assert pending.state is MoveSubmissionState.PENDING_CONFIRMATION
		# Account state can report completion before the game stream's final event.
		assert controller.reconcile_active_competitive_games(("other001",)) == ()
		session.mark_finalizing()
		assert session.state.value == "finalizing"
		assert source.move_writable is False
		assert source.current_position.fen == initial.fen
		assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False

		# A failed final stream remains inspectable; reconnect and accept the terminal snapshot.
		session.mark_error()
		session.mark_reconnecting()
		session.begin_connection()
		assert session.apply_event(_game_state("e2e4", status="resign", winner="black"))
		terminal = session.snapshot
		assert terminal is not None
		assert terminal.status == "resign"
		assert terminal.winner == "black"
		assert terminal.moves == ("e2e4",)
		assert session.pending_move is not None
		assert session.pending_move.state is MoveSubmissionState.CONFIRMED
		assert controller.apply_online_snapshot(terminal)
		controller.finish_online_game(terminal.game_id, terminal.status)
		assert source.current_position.fen == terminal.fen
		assert source.previous_position()
		assert source.current_position.fen == initial.fen
		assert source.return_to_live()
		assert source.current_position.fen == terminal.fen
		assert controller.active_competitive_game_ids == frozenset({"other001"})
		assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False

		# Duplicate terminal events and late old-session events cannot alter the result.
		assert session.apply_event(_game_state("e2e4", status="resign", winner="black")) is False
		assert controller.apply_online_snapshot(terminal) is False
		controller.begin_online_game("newgame1")
		assert controller.apply_online_snapshot(terminal) is False
		assert controller.mode is AppMode.ONLINE_GAME
		assert controller.active_competitive_game_ids == frozenset({"other001", "newgame1"})
	finally:
		source.close()
