from __future__ import annotations

import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
	InteractionMode,
	resolve_default_mode,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import (
	HistoryNavigator,
	MoveSubmitter,
	OfficialBroadcastPositionSource,
	OfflineGamePositionSource,
	OnlineGamePositionSource,
	PGNReviewPositionSource,
	PositionReader,
	SpectatorPositionSource,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineOptions
from globalPlugins.accessibleLichess.accessible_lichess.lichess.online_session import OnlineGameSession
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator import SpectatorPlayer
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSnapshot
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import (
	Capability,
	GameContext,
	PolicyAction,
	PolicyError,
	PolicyReasonCode,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.service import PolicyRequest, PolicyService
from globalPlugins.accessibleLichess.accessible_lichess.sessions.models import SessionAction
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import OfflineGameSession
from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
	SpectatorAnalysisPositionSource,
	SpectatorCursor,
	SpectatorHistory,
)

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
AFTER_E5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
PGN = '[Event "Test"]\n[White "Alice"]\n[Black "Bob"]\n\n1. e4 e5 *\n'


class FakeAPI:
	def __init__(self):
		self.calls: list[str] = []

	def post(self, path: str) -> bytes:
		self.calls.append(path)
		return b""


def game_full() -> dict:
	return {
		"type": "gameFull",
		"id": "game-1",
		"rated": True,
		"variant": {"key": "standard"},
		"clock": {"initial": 300, "increment": 2},
		"white": {"id": "me", "name": "Local"},
		"black": {"id": "opponent", "name": "Other"},
		"state": {"moves": "", "wtime": 300000, "btime": 300000, "status": "started"},
	}


def spectator_snapshot(fen: str, turns: int, revision: int, *, last_move: str | None = None) -> SpectatorSnapshot:
	return SpectatorSnapshot(
		"abcd1234", fen, START, turns, "started", last_move, False, SpectatorPlayer(), SpectatorPlayer(),
		"standard", None, False, None, None, revision,
	)


def test_pgn_adapter_is_read_only_and_uses_an_isolated_cursor() -> None:
	review = PGNReview.from_text(PGN)
	review.seek(1)
	source = PGNReviewPositionSource(review, source_id="pgn:import-1")
	changes = []
	unsubscribe = source.subscribe_position_changes(changes.append)
	initial = source.current_position

	assert isinstance(source, PositionReader)
	assert isinstance(source, HistoryNavigator)
	assert not isinstance(source, MoveSubmitter)
	assert source.policy_context is GameContext.COMPLETED_GAME_REVIEW
	assert source.default_mode_intent is InteractionMode.ANALYZE
	assert source.play_ready is False
	assert source.capabilities == frozenset({
		Capability.BOARD_INSPECTION,
		Capability.SOURCE_HISTORY_NAVIGATION,
		Capability.HYPOTHETICAL_BRANCH_EDITING,
		Capability.ENGINE_RECOMMENDATIONS,
	})
	assert source.source_identity == initial.source_id
	assert source.next_position() is True
	assert source.source_identity == source.current_position.source_id
	assert source.current_position.cursor_id != initial.cursor_id
	assert changes == [source.current_position]
	assert review.index == 1
	assert source.previous_position() is True
	unsubscribe()
	unsubscribe()
	assert source.first_position() is True
	assert source.next_position() is True
	assert len(changes) == 2
	assert source.latest_position() is True
	assert source.history_state.can_next is False
	assert source.history_state.following_live is False
	assert source.history_state.can_return_to_live is False
	assert source.return_to_live() is False


def test_pgn_adapter_can_share_the_controller_review_cursor_when_composed_in_a_workspace() -> None:
	review = PGNReview.from_text(PGN)
	source = PGNReviewPositionSource(review, source_id="workspace-1", fork_review=False)

	assert source.next_position() is True
	assert review.index == 1
	assert source.current_position.source_id.source_id == "workspace-1"
	source.close()


def test_offline_adapter_delegates_moves_and_rejects_stale_position_refs() -> None:
	policy = PolicyService()
	session = OfflineGameSession(
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE),
		session_id="offline-1",
		policy_service=policy,
	)
	source = OfflineGamePositionSource(
		session, policy_service=policy, interaction_mode=lambda: InteractionMode.PLAY
	)
	assert source.default_mode_intent is InteractionMode.PLAY
	assert source.play_ready is True
	changes = []
	source.subscribe_position_changes(changes.append)
	before = source.current_position
	assert isinstance(source, MoveSubmitter)
	assert isinstance(source, PositionReader)
	assert not isinstance(source, HistoryNavigator)

	request_id = source.submit_move("e2e4", before)

	assert request_id
	assert source.current_position.fen == AFTER_E4
	assert source.current_position.source_id == before.source_id
	assert source.current_position.cursor_id != before.cursor_id
	assert changes[-1] == source.current_position
	with pytest.raises(PolicyError) as error:
		source.submit_move("e7e5", before)
	assert error.value.reason_code is PolicyReasonCode.AUTHORIZATION_STALE
	source.close()
	session.close()


def test_offline_adapter_rejects_real_moves_outside_play_mode() -> None:
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	source = OfflineGamePositionSource(session)

	with pytest.raises(PolicyError, match="Play mode") as error:
		source.submit_move("e2e4", source.current_position)
	assert error.value.reason_code is PolicyReasonCode.INTERACTION_MODE_RESTRICTED

	assert session.snapshot.move_uci == ()
	source.close()
	session.close()


def test_active_engine_game_resolves_to_play_from_incoming_source_readiness():
	session = OfflineGameSession(GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.WHITE,
		engine_options=EngineOptions(path="engine.exe"),
	))
	source = OfflineGamePositionSource(session)

	assert source.play_ready is True
	assert source.default_mode_intent is InteractionMode.PLAY
	assert resolve_default_mode(
		InteractionMode.PLAY,
		can_play=source.play_ready,
		can_analyze=False,
	) is InteractionMode.PLAY

	source.close()
	session.close()


def test_paused_engine_game_remains_play_ready_for_automatic_resume():
	session = OfflineGameSession(GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.WHITE,
		engine_options=EngineOptions(path="engine.exe"),
	))
	source = OfflineGamePositionSource(session)
	session.perform_action(SessionAction.PAUSE)

	assert source.play_ready is True
	assert source.default_mode_intent is InteractionMode.PLAY

	source.close()
	session.close()


def test_offline_adapter_can_bind_the_active_workspace_source_identity() -> None:
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE), session_id="offline-identity")
	source = OfflineGamePositionSource(session, source_id="workspace-1")

	assert source.source_identity.source_id == "workspace-1"
	assert source.current_position.source_id == source.source_identity
	assert source.policy_context is GameContext.ACTIVE_COMPETITIVE_GAME
	assert Capability.MOVE_SUBMISSION in source.capabilities
	assert Capability.HYPOTHETICAL_BRANCH_EDITING in source.capabilities
	source.close()
	session.close()


def test_paused_offline_engine_practice_keeps_analysis_context() -> None:
	session = OfflineGameSession(
		GameSettings(
			OpponentKind.ENGINE,
			PlayerColor.WHITE,
			engine_options=EngineOptions(path="engine.exe"),
		),
		session_id="offline-practice",
	)
	source = OfflineGamePositionSource(session)
	session.perform_action(SessionAction.PAUSE)

	assert source.policy_context is GameContext.OFFLINE_ANALYSIS
	assert source.default_mode_intent is InteractionMode.PLAY
	assert source.play_ready is True
	assert Capability.ENGINE_RECOMMENDATIONS in source.capabilities

	source.close()
	session.close()


def test_human_vs_human_source_grants_engine_recommendations_after_completion_only() -> None:
	policy = PolicyService()
	session = OfflineGameSession(
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE), policy_service=policy
	)
	source = OfflineGamePositionSource(
		session, policy_service=policy, interaction_mode=lambda: InteractionMode.PLAY
	)
	session.perform_action(SessionAction.PAUSE)
	assert Capability.ENGINE_RECOMMENDATIONS not in source.capabilities
	session.perform_action(SessionAction.RESIGN)

	assert source.policy_context is GameContext.COMPLETED_GAME_REVIEW
	assert Capability.ENGINE_RECOMMENDATIONS in source.capabilities
	assert Capability.MOVE_SUBMISSION not in source.capabilities
	policy.require(
		PolicyRequest(
			action=PolicyAction.CAPABILITY_ACCESS,
			context=source.policy_context,
			source_capabilities=source.capabilities,
			capability=Capability.ENGINE_RECOMMENDATIONS,
		)
	)
	source.close()
	session.close()


def test_online_game_source_allows_analysis_after_authoritative_game_end() -> None:
	session = OnlineGameSession(FakeAPI(), "me")
	session.apply_event(game_full())
	source = OnlineGamePositionSource(session, game_id="game-1")
	assert Capability.ENGINE_RECOMMENDATIONS not in source.capabilities

	session.apply_event({
		"type": "gameState",
		"moves": "e2e4",
		"wtime": 299000,
		"btime": 300000,
		"status": "mate",
		"winner": "white",
	})

	assert source.policy_context is GameContext.COMPLETED_GAME_REVIEW
	assert Capability.ENGINE_RECOMMENDATIONS in source.capabilities
	assert Capability.MOVE_SUBMISSION not in source.capabilities
	source.close()
	session.close()


def test_freeform_analysis_source_can_use_engine_without_an_engine_opponent() -> None:
	session = OfflineGameSession(
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, analysis_only=True),
		session_id="offline-freeform",
	)
	source = OfflineGamePositionSource(session)

	assert source.policy_context is GameContext.OFFLINE_ANALYSIS
	assert source.default_mode_intent is InteractionMode.ANALYZE
	assert source.play_ready is False
	assert Capability.ENGINE_RECOMMENDATIONS in source.capabilities
	assert Capability.HYPOTHETICAL_BRANCH_EDITING in source.capabilities
	assert Capability.MOVE_SUBMISSION not in source.capabilities
	source.close()
	session.close()


def test_offline_source_cursor_identity_is_scoped_to_the_underlying_session() -> None:
	first_session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	second_session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	first = OfflineGamePositionSource(first_session, source_id="workspace-1")
	second = OfflineGamePositionSource(second_session, source_id="workspace-1")

	assert first.current_position.source_id == second.current_position.source_id
	assert first.current_position.cursor_id != second.current_position.cursor_id
	first.close()
	second.close()
	first_session.close()
	second_session.close()


def test_offline_adapter_checks_shared_policy_before_delegating_read_only_move(monkeypatch) -> None:
	policy = PolicyService()
	session = OfflineGameSession(
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE), policy_service=policy
	)
	source = OfflineGamePositionSource(
		session, policy_service=policy, interaction_mode=lambda: InteractionMode.PLAY
	)
	position = source.current_position
	session.perform_action(SessionAction.RESIGN)
	monkeypatch.setattr(
		session,
		"request_move",
		lambda *args, **kwargs: pytest.fail("read-only move reached the session owner"),
	)

	with pytest.raises(PolicyError) as error:
		source.submit_move("e2e4", position)

	assert error.value.reason_code is PolicyReasonCode.SOURCE_CAPABILITY_UNAVAILABLE
	assert session.snapshot.move_uci == ()
	source.close()
	session.close()


def test_online_adapter_preserves_server_revision_live_follow_and_request_identity() -> None:
	api = FakeAPI()
	session = OnlineGameSession(api, "me")
	session.apply_event(game_full())
	source = OnlineGamePositionSource(
		session, game_id="game-1", interaction_mode=lambda: InteractionMode.PLAY
	)
	changes = []
	source.subscribe_position_changes(changes.append)
	initial = source.current_position
	assert source.move_writable is True

	request_id = source.submit_move("e2e4", initial)
	assert request_id == session.pending_move.request_id
	assert source.move_writable is False
	assert Capability.MOVE_SUBMISSION not in source.capabilities
	assert source.current_position == initial
	assert source.default_mode_intent is InteractionMode.PLAY
	assert source.play_ready is True
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	assert source.move_writable is False  # The server-confirmed turn belongs to the opponent.
	assert Capability.MOVE_SUBMISSION not in source.capabilities
	assert source.current_position.fen == AFTER_E4
	assert source.current_position.revision == session.snapshot.revision
	assert changes[-1] == source.current_position

	assert source.previous_position() is True
	assert source.default_mode_intent is InteractionMode.VIEW
	assert source.play_ready is False
	historical = source.current_position
	session.apply_event({"type": "gameState", "moves": "e2e4 e7e5", "wtime": 299000, "btime": 299000, "status": "started"})
	assert source.current_position.fen == START
	assert source.current_position.cursor_id == historical.cursor_id
	assert source.current_position.revision > historical.revision
	with pytest.raises(ValueError, match="live"):
		source.submit_move("e7e5", source.current_position)
	assert source.latest_position() is True
	assert source.history_state.following_live is False
	assert source.return_to_live() is True
	assert source.default_mode_intent is InteractionMode.PLAY
	assert source.play_ready is True
	assert source.history_state.following_live is True
	assert source.default_mode_intent is InteractionMode.PLAY
	assert source.current_position.fen == AFTER_E5
	assert source.move_writable is True
	assert Capability.MOVE_SUBMISSION in source.capabilities
	session.mark_reconnecting()
	assert source.move_writable is False
	assert source.play_ready is False
	assert source.default_mode_intent is InteractionMode.VIEW
	source.close()


def test_online_clock_update_refreshes_revision_without_position_notification() -> None:
	session = OnlineGameSession(FakeAPI(), "me")
	session.apply_event(game_full())
	source = OnlineGamePositionSource(session, game_id="game-1")
	changes = []
	source.subscribe_position_changes(changes.append)
	initial = source.current_position

	session.apply_event({"type": "gameState", "moves": "", "wtime": 299000, "btime": 300000, "status": "started"})

	assert source.current_position.revision > initial.revision
	assert source.current_position.same_analysis_target(initial)
	assert changes == []
	source.close()


def test_online_move_submission_accepts_clock_revision_change_at_same_position() -> None:
	session = OnlineGameSession(FakeAPI(), "me")
	session.apply_event(game_full())
	source = OnlineGamePositionSource(
		session,
		game_id="game-1",
		interaction_mode=lambda: InteractionMode.PLAY,
	)
	initial = source.current_position
	session.apply_event({"type": "gameState", "moves": "", "wtime": 299000, "btime": 300000, "status": "started"})

	request_id = source.submit_move("e2e4", initial)

	assert request_id == session.pending_move.request_id
	assert session.pending_move.uci == "e2e4"
	source.close()


def test_online_adapter_rejects_real_moves_outside_play_mode() -> None:
	session = OnlineGameSession(FakeAPI(), "me")
	session.apply_event(game_full())
	source = OnlineGamePositionSource(session, game_id="game-1")

	with pytest.raises(PolicyError, match="Play mode") as error:
		source.submit_move("e2e4", source.current_position)
	assert error.value.reason_code is PolicyReasonCode.INTERACTION_MODE_RESTRICTED

	assert session.pending_move is None
	source.close()


def test_online_adapter_can_bind_workspace_identity_without_changing_server_request_ownership() -> None:
	session = OnlineGameSession(FakeAPI(), "me")
	session.apply_event(game_full())
	source = OnlineGamePositionSource(
		session,
		game_id="game-1",
		source_id="workspace-1",
		interaction_mode=lambda: InteractionMode.PLAY,
	)

	assert source.source_identity.source_id == "workspace-1"
	assert source.current_position.source_id == source.source_identity
	assert source.policy_context is GameContext.ACTIVE_COMPETITIVE_GAME
	assert Capability.HYPOTHETICAL_BRANCH_EDITING not in source.capabilities
	assert Capability.MOVE_SUBMISSION in source.capabilities
	request_id = source.submit_move("e2e4", source.current_position)
	assert request_id == session.pending_move.request_id
	source.close()


@pytest.mark.parametrize("account_state", ("clear", "active", "unknown"))
def test_completed_online_source_exposes_analysis_only_after_account_activity_is_safe(account_state: str) -> None:
	policy = PolicyService()
	if account_state == "active":
		policy.register_active_competitive_game("other-game")
	elif account_state == "unknown":
		policy.mark_account_activity_unknown()
	session = OnlineGameSession(FakeAPI(), "me", policy_service=policy)
	session.apply_event(game_full())
	session.apply_event({"type": "gameState", "moves": "", "status": "resign", "winner": "black"})
	source = OnlineGamePositionSource(session, game_id="game-1")

	if account_state == "clear":
		assert source.policy_context is GameContext.COMPLETED_GAME_REVIEW
		assert Capability.ENGINE_RECOMMENDATIONS in source.capabilities
		assert Capability.HYPOTHETICAL_BRANCH_EDITING in source.capabilities
	else:
		assert source.policy_context is GameContext.ACTIVE_COMPETITIVE_GAME
		assert Capability.ENGINE_RECOMMENDATIONS not in source.capabilities
		assert Capability.HYPOTHETICAL_BRANCH_EDITING not in source.capabilities
	source.close()


def test_online_cursor_identity_is_scoped_to_the_owning_game() -> None:
	first_session = OnlineGameSession(FakeAPI(), "me")
	second_session = OnlineGameSession(FakeAPI(), "me")
	first_session.apply_event(game_full())
	second_game = game_full()
	second_game["id"] = "game-2"
	second_session.apply_event(second_game)
	first = OnlineGamePositionSource(first_session, game_id="game-1", source_id="workspace-1")
	second = OnlineGamePositionSource(second_session, game_id="game-2", source_id="workspace-1")

	assert first.current_position.source_id == second.current_position.source_id
	assert first.current_position.cursor_id != second.current_position.cursor_id
	first.close()
	second.close()


@pytest.mark.parametrize(
	"source_type,namespace",
	[(SpectatorPositionSource, "arena"), (OfficialBroadcastPositionSource, "broadcast")],
)
def test_spectator_and_broadcast_adapters_share_navigation_but_not_move_submission(
	source_type, namespace: str,
) -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(spectator_snapshot(AFTER_E5, 2, 7))
	source = source_type(cursor)
	changes = []
	unsubscribe = source.subscribe_position_changes(changes.append)

	assert isinstance(source, PositionReader)
	assert isinstance(source, HistoryNavigator)
	assert not isinstance(source, MoveSubmitter)
	assert source.source_identity.source_id == f"lichess:{namespace}:abcd1234"
	assert source.default_mode_intent is InteractionMode.VIEW
	assert source.play_ready is False
	assert source.history_state.following_live is True
	analysis_source = SpectatorAnalysisPositionSource(cursor, PolicyService())
	assert source.current_position.cursor_id == analysis_source.position_id
	assert source.previous_position() is True
	assert source.current_position.fen == AFTER_E4
	assert source.history_state.following_live is False
	assert source.history_state.can_return_to_live is True
	after_nf3 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"
	cursor.update_live(spectator_snapshot(after_nf3, 3, 8, last_move="g1f3"))
	assert source.current_position.fen == AFTER_E4
	assert source.current_position.cursor_id == changes[0].cursor_id
	assert source.return_to_live() is True
	assert source.current_position.fen == after_nf3
	assert source.current_position.revision == 8
	assert len(changes) == 2
	unsubscribe()
	cursor.previous_move()
	assert len(changes) == 2
	analysis_source.close()
	source.close()


def test_spectator_source_can_use_workspace_identity_for_workspace_snapshot_consistency() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.update_live(spectator_snapshot(START, 0, 1))
	source = SpectatorPositionSource(cursor, source_id="workspace-1")

	assert source.source_identity.source_id == "workspace-1"
	assert source.current_position.source_id == source.source_identity
	source.close()


def test_spectator_history_projection_uses_validated_bound_when_live_is_ahead() -> None:
	board = chess.Board()
	moves = []
	fens = [board.fen()]
	for uci in ("g1f3", "g8f6", "f3g1", "f6g8") * 7 + (
		"e2e4", "e7e5", "g1f3", "g8f6", "f3g1",
	):
		move = board.parse_uci(uci)
		board.push(move)
		moves.append(uci)
		fens.append(board.fen())

	cursor = SpectatorCursor("abcd1234")
	partial_history = SpectatorHistory(tuple(fens[:31]), tuple(moves[:30]), None)
	assert cursor.load_history(partial_history, expected_fen=fens[30]) is True
	live_board = board.copy()
	for uci in ("f6g8", "b1c3", "b8c6", "c3b1", "c6b8"):
		live_board.push_uci(uci)
	cursor.update_live(spectator_snapshot(live_board.fen(), 35, 8, last_move="c6b8"))
	source = SpectatorPositionSource(cursor)

	state = source.history_state
	assert state.current_index == 35
	assert state.last_index == 30
	assert state.complete is False
	assert state.can_previous is False
	assert state.can_next is False
	assert state.can_first is True
	assert state.can_return_to_live is False
	assert state.can_latest_history is True
	assert source.latest_position() is True
	assert source.current_position.fen == fens[30]
	assert source.history_state.current_index == 30
	assert source.history_state.can_next is False
	assert source.previous_position() is True
	assert source.current_position.fen == fens[29]
	assert source.next_position() is True
	assert source.current_position.fen == fens[30]
	assert source.return_to_live() is True
	assert source.current_position.fen == live_board.fen()
	source.close()


def test_spectator_history_arrival_does_not_change_engine_target_for_same_fen() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.update_live(spectator_snapshot(AFTER_E5, 2, 7))
	source = SpectatorPositionSource(cursor)
	changes = []
	source.subscribe_position_changes(changes.append)
	before = source.current_position

	assert cursor.load_pgn(PGN, expected_fen=AFTER_E5) is True

	assert source.current_position.same_analysis_target(before)
	assert changes == []
	source.close()
