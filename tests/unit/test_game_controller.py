import globalPlugins.accessibleLichess  # noqa: F401 - adds the bundled chess package to sys.path
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.controller.game_controller import (
	OfflineGameController,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.controller import EngineAnalysisController
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineOptions
from globalPlugins.accessibleLichess.accessible_lichess.engine.opponent import EngineOpponentController
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import (
	Capability,
	GameContext,
	PolicyError,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import OfflineGameSession


class FakeService:
	def __init__(self):
		self.requests = []
		self.analysis_starts = []
		self.stop_calls = 0

	def start_opponent_move(self, fen, options, difficulty, *, session_id, position_revision, callback):
		request_id = f"engine-{len(self.requests) + 1}"
		self.requests.append((fen, session_id, position_revision, callback, request_id))
		return request_id

	def start_analysis(self, fen, options, *, position_id, callback, use_cache=False, progressive=False):
		self.analysis_starts.append((fen, position_id, callback))
		return f"analysis-{len(self.analysis_starts)}"

	def stop_analysis(self, search_id=None):
		self.stop_calls += 1
		return True

	def shutdown(self):
		return None


def test_game_controller_renders_only_accepted_session_revision():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	board = ChessController(GameContext.ACTIVE_COMPETITIVE_GAME)
	game = OfflineGameController(session, board)
	changes = []
	game.subscribe_position_changes(lambda: changes.append(game.position_id))

	game.request_move("e2e4")

	assert board.fen == session.snapshot.fen
	assert board.last_move is not None and board.last_move.uci == "e2e4"
	assert len(changes) == 1
	game.close()


def test_game_controller_rejects_human_move_when_interaction_mode_is_not_play():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	board = ChessController()
	game = OfflineGameController(session, board)

	with pytest.raises(PolicyError, match="Play mode") as error:
		game.request_move("e2e4")

	assert error.value.reason_code.value == "interactionModeRestricted"
	assert session.snapshot.move_uci == ()
	game.close()


def test_real_offline_move_remains_available_while_account_activity_is_unknown():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	board = ChessController(GameContext.ACTIVE_COMPETITIVE_GAME)
	board.policy_service.mark_account_activity_unknown()
	game = OfflineGameController(session, board)

	game.request_move("e2e4")

	assert session.snapshot.move_uci == ("e2e4",)
	game.close()


def test_engine_position_snapshot_is_atomic_for_offline_game_controller():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, analysis_only=True))
	game = OfflineGameController(session, ChessController())

	fen, position_id = game.engine_position_snapshot()
	assert fen == session.snapshot.fen
	assert position_id == game.position_id
	assert game.engine_position_is_current(position_id) is True

	session.request_move("e2e4", session.snapshot.position_revision)
	assert game.engine_position_is_current(position_id) is False
	game.close()


def test_offline_session_render_cannot_replace_board_during_active_account_game():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, analysis_only=True))
	board = ChessController(GameContext.ACTIVE_COMPETITIVE_GAME)
	game = OfflineGameController(session, board)
	board.begin_online_game("game-1")
	online_fen = board.fen

	session.request_move("e2e4", session.snapshot.position_revision)

	assert board.fen == online_fen
	assert board.context.value == "activeCompetitiveGame"
	assert board.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False
	game.close()


def test_rejected_move_preserves_board_focus_and_move_origin():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	board = ChessController(GameContext.ACTIVE_COMPETITIVE_GAME)
	game = OfflineGameController(session, board)
	board.select_move_origin("e2")
	before = board.fen
	rejections = []
	game.subscribe_move_rejections(rejections.append)

	game.request_move("e2e5")

	assert board.fen == before
	assert board.focused_square == "e2"
	assert board.move_origin == "e2"
	assert session.snapshot.move_uci == ()
	assert len(rejections) == 1
	assert rejections[0].reason
	game.close()


def test_session_replacement_unsubscribes_old_events_and_closes_engine_request():
	settings = GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.WHITE,
		engine_options=EngineOptions(path="stockfish.exe"),
	)
	old_session = OfflineGameSession(settings)
	service = FakeService()
	old_engine = EngineOpponentController(old_session, service)
	board = ChessController(GameContext.ACTIVE_COMPETITIVE_GAME)
	game = OfflineGameController(old_session, board, old_engine)
	game.request_move("e2e4")
	assert len(service.requests) == 1

	new_session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	game.replace_session(new_session)
	new_fen = board.fen
	old_session.request_move("d2d4", 1, actor="engine")

	assert service.stop_calls == 1
	assert board.fen == new_fen
	assert game.session is new_session
	game.close()


def test_human_game_denies_analysis_at_controller_boundary():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	board = ChessController()
	game = OfflineGameController(session, board)
	service = FakeService()
	analysis = EngineAnalysisController(game, service)

	with pytest.raises(PolicyError):
		analysis.start_analysis(EngineOptions(path="unused"))
	assert service.analysis_starts == []
	analysis.shutdown()
	game.close()


def test_paused_engine_game_allows_practice_analysis_and_resume_cancels_it():
	session = OfflineGameSession(GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.WHITE,
		engine_options=EngineOptions(path="stockfish.exe"),
	))
	session.perform_action("pause")
	game = OfflineGameController(session, ChessController())
	service = FakeService()
	analysis = EngineAnalysisController(game, service)
	analysis.start_analysis(EngineOptions(path="unused"))
	assert len(service.analysis_starts) == 1

	session.perform_action("resume")

	assert service.stop_calls == 1
	assert not analysis.is_result_current(type("Result", (), {
		"search_id": "analysis-1",
		"position_id": game.position_id,
	})())
	analysis.shutdown()
	game.close()


def test_pausing_local_human_game_does_not_enable_engine_analysis():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	session.perform_action("pause")
	game = OfflineGameController(session, ChessController())
	service = FakeService()
	analysis = EngineAnalysisController(game, service)

	with pytest.raises(PolicyError):
		analysis.start_analysis(EngineOptions(path="unused"))
	assert service.analysis_starts == []
	analysis.shutdown()
	game.close()


def test_analysis_only_offline_board_preserves_local_analysis_capability():
	session = OfflineGameSession(GameSettings(
		OpponentKind.HUMAN,
		PlayerColor.WHITE,
		analysis_only=True,
	))
	game = OfflineGameController(session, ChessController())
	service = FakeService()
	analysis = EngineAnalysisController(game, service)

	analysis.start_analysis(EngineOptions(path="unused"))

	assert len(service.analysis_starts) == 1
	analysis.shutdown()
	game.close()
