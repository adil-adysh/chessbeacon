import threading
from dataclasses import dataclass

import chess
import globalPlugins.accessibleLichess  # noqa: F401 - adds the bundled chess package to sys.path
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	EngineDifficulty,
	EngineOptions,
	OpponentMoveResult,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.opponent import EngineOpponentController
from globalPlugins.accessibleLichess.accessible_lichess.engine.service import EngineService
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.models import (
	EngineError,
	SessionAction,
	SessionStatus,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import OfflineGameSession


@dataclass
class Option:
	min: int | None = None
	max: int | None = None


class FakeUciEngine:
	def __init__(self, *, strengths: bool = True, block: bool = False, illegal: bool = False):
		self.options = {"Threads": Option(1, 8), "Hash": Option(1, 2048)}
		if strengths:
			self.options.update({
				"UCI_LimitStrength": Option(),
				"UCI_Elo": Option(1200, 2400),
				"Skill Level": Option(0, 20),
			})
		self.configured = {}
		self.block = block
		self.illegal = illegal
		self.play_entered = threading.Event()
		self.stopped = threading.Event()
		self.released = threading.Event()
		self.analysis_calls = 0
		self.play_limit = None
		self.closed = False

	def ping(self):
		return None

	def configure(self, options):
		self.configured.update(options)

	def play(self, board, limit):
		self.play_entered.set()
		self.play_limit = limit
		if self.block:
			self.released.wait(2)
		uci = "e2e5" if self.illegal else "e2e4" if board.turn else "e7e5"
		return type("PlayResult", (), {"move": chess.Move.from_uci(uci)})()

	def analysis(self, *_args, **_kwargs):
		self.analysis_calls += 1
		raise AssertionError("opponent moves must use the UCI play operation")

	def stop(self):
		self.stopped.set()
		self.released.set()

	def quit(self):
		return None

	def close(self):
		self.closed = True


class FakeService:
	def __init__(self):
		self.requests = []
		self.stop_calls = 0
		self.stopped_ids = []
		self.active_search_id = None

	def start_opponent_move(self, fen, options, difficulty, *, session_id, position_revision, callback):
		request_id = f"request-{len(self.requests) + 1}"
		self.requests.append((fen, options, difficulty, session_id, position_revision, callback, request_id))
		self.active_search_id = request_id
		return request_id

	def stop_analysis(self, search_id=None):
		self.stop_calls += 1
		if search_id is not None:
			self.stopped_ids.append(search_id)
			if self.active_search_id == search_id:
				self.active_search_id = None
		return True


def _options(tmp_path, **kwargs) -> EngineOptions:
	path = tmp_path / "stockfish.exe"
	path.write_text("mock engine")
	return EngineOptions(path=str(path), **kwargs)


def _opponent_service(*args, **kwargs) -> EngineService:
	kwargs.setdefault("authorize", lambda: None)
	kwargs.setdefault("authorize_opponent", lambda: None)
	return EngineService(*args, **kwargs)


def test_opponent_search_uses_play_and_returns_legal_move_without_analysis_variations(tmp_path):
	engine = FakeUciEngine()
	service = _opponent_service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	request_id = service.start_opponent_move(
		chess.STARTING_FEN,
		_options(tmp_path),
		EngineDifficulty.MEDIUM,
		session_id="game-1",
		position_revision=4,
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	result = results[0]
	assert result.request_id == request_id
	assert (result.session_id, result.position_revision) == ("game-1", 4)
	assert result.uci == "e2e4"
	assert result.error is None
	assert engine.analysis_calls == 0
	assert engine.play_limit.time is not None and engine.play_limit.time > 0
	service.shutdown()


def test_engine_opponent_uses_distinct_authorization_from_analysis(tmp_path):
	engine = FakeUciEngine()
	analysis_denied = threading.Event()
	opponent_authorized = threading.Event()

	def deny_analysis():
		analysis_denied.set()
		raise AssertionError("engine-opponent play must not use the analysis authorization")

	service = _opponent_service(
		engine_factory=lambda *_args, **_kwargs: engine,
		authorize=deny_analysis,
		authorize_opponent=opponent_authorized.set,
	)
	completed = threading.Event()
	results = []
	service.start_opponent_move(
		chess.STARTING_FEN,
		_options(tmp_path),
		EngineDifficulty.MEDIUM,
		session_id="game-1",
		position_revision=0,
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	assert results[0].uci == "e2e4"
	assert opponent_authorized.is_set()
	assert not analysis_denied.is_set()
	service.shutdown()


def test_engine_difficulty_uses_advertised_strength_and_bounded_fallback(tmp_path):
	engine = FakeUciEngine()
	service = _opponent_service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	service.start_opponent_move(
		chess.STARTING_FEN,
		_options(tmp_path),
		EngineDifficulty.BEGINNER,
		session_id="game-1",
		position_revision=0,
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	assert engine.configured["UCI_LimitStrength"] is True
	assert engine.configured["UCI_Elo"] == 1200
	assert "1200" in results[0].effective_strength
	service.shutdown()

	weak_engine = FakeUciEngine(strengths=False)
	fallback_service = _opponent_service(engine_factory=lambda *_args, **_kwargs: weak_engine)
	fallback_complete = threading.Event()
	fallback_results = []
	fallback_service.start_opponent_move(
		chess.STARTING_FEN,
		_options(tmp_path, time_limit=10),
		EngineDifficulty.BEGINNER,
		session_id="game-2",
		position_revision=0,
		callback=lambda result: (fallback_results.append(result), fallback_complete.set()),
	)
	assert fallback_complete.wait(2)
	assert weak_engine.play_limit.time <= 0.5
	assert "bounded" in fallback_results[0].effective_strength
	fallback_service.shutdown()


def test_opponent_time_is_owned_by_difficulty_not_analysis_preferences(tmp_path):
	engine = FakeUciEngine(strengths=False)
	service = _opponent_service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	try:
		service.start_opponent_move(
			chess.STARTING_FEN,
			_options(tmp_path, time_limit=30, depth_limit=25, node_limit=10_000_000),
			EngineDifficulty.MAXIMUM,
			session_id="game-1",
			position_revision=0,
			callback=lambda _result: completed.set(),
		)
		assert completed.wait(2)
		assert engine.play_limit.time == EngineDifficulty.MAXIMUM.fallback_seconds
	finally:
		service.shutdown()


def test_offline_workspace_resolves_the_selected_opponent_engine_profile(monkeypatch, tmp_path):
	from types import SimpleNamespace

	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(__import__("sys").modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineRole
	from globalPlugins.accessibleLichess.accessible_lichess.ui.workspace_dialog import ChessDialog

	expected = EngineOptions(
		path=str(tmp_path / "opponent-engine.exe"),
		threads=6,
		hash_mb=512,
		installation_id="opponent-engine",
		uci_options=(("UCI_ShowWDL", True),),
	)
	resolved = []
	dialog = ChessDialog.__new__(ChessDialog)
	dialog._engine_selection = SimpleNamespace(
		registry=SimpleNamespace(get_installation=lambda installation_id: expected if installation_id == "opponent-engine" else None),
		resolve_options=lambda role, *, installation_id=None: (
			resolved.append((role, installation_id)) or expected
		)
	)

	assert dialog._offline_engine_options(installation_id="opponent-engine") == expected
	assert resolved == [(EngineRole.OPPONENT, "opponent-engine")]


def test_illegal_or_missing_engine_move_returns_typed_error(tmp_path):
	engine = FakeUciEngine(illegal=True)
	service = _opponent_service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	service.start_opponent_move(
		chess.STARTING_FEN,
		_options(tmp_path),
		EngineDifficulty.MEDIUM,
		session_id="game-1",
		position_revision=0,
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	assert results[0].uci is None
	assert results[0].error is not None
	service.shutdown()


def test_stopping_opponent_search_cancels_uci_play(tmp_path):
	engine = FakeUciEngine(block=True)
	service = _opponent_service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	request_id = service.start_opponent_move(
		chess.STARTING_FEN,
		_options(tmp_path),
		EngineDifficulty.MEDIUM,
		session_id="game-1",
		position_revision=0,
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert engine.play_entered.wait(2)
	assert service.stop_analysis() is True
	assert engine.stopped.wait(1)
	assert completed.wait(2)
	assert results[0].request_id == request_id
	assert results[0].cancelled is True
	assert results[0].uci is None
	service.shutdown()


def test_opponent_search_finishes_before_later_analysis_uses_engine(tmp_path):
	class SerialEngine(FakeUciEngine):
		def __init__(self):
			super().__init__(block=True)
			self.playing = threading.Event()
			self.analysis_entered = threading.Event()
			self.analysis_overlapped_play = False

		def play(self, board, limit):
			self.playing.set()
			try:
				return super().play(board, limit)
			finally:
				self.playing.clear()

		def analysis(self, board, limit, *, multipv=None):
			self.analysis_overlapped_play = self.playing.is_set()
			self.analysis_entered.set()
			return type("Analysis", (), {
				"multipv": [{
					"score": chess.engine.PovScore(chess.engine.Cp(10), chess.WHITE),
					"pv": [chess.Move.from_uci("e2e4")],
				}],
				"wait": lambda _self: None,
				"stop": lambda _self: None,
			})()

	engine = SerialEngine()
	service = _opponent_service(engine_factory=lambda *_args, **_kwargs: engine)
	opponent_done = threading.Event()
	opponent_results = []
	service.start_opponent_move(
		chess.STARTING_FEN,
		_options(tmp_path),
		EngineDifficulty.MEDIUM,
		session_id="game-1",
		position_revision=0,
		callback=lambda result: (opponent_results.append(result), opponent_done.set()),
	)
	assert engine.play_entered.wait(2)
	analysis_done = threading.Event()
	analysis_results = []
	service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path),
		position_id="position-1",
		callback=lambda result: (analysis_results.append(result), analysis_done.set()),
	)
	assert opponent_done.wait(2)
	assert analysis_done.wait(2)
	assert engine.analysis_entered.is_set()
	assert engine.analysis_overlapped_play is False
	assert opponent_results[0].cancelled is True
	service.shutdown()


def test_controller_auto_moves_for_engine_turn_and_rejects_stale_restart_result():
	settings = GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.WHITE,
		engine_options=EngineOptions(path="stockfish.exe"),
	)
	session = OfflineGameSession(settings)
	service = FakeService()
	controller = EngineOpponentController(session, service)
	controller.start_if_engine_turn()
	assert service.requests == []
	session.request_move("e2e4", 0)
	assert len(service.requests) == 1
	old_request = service.requests[0]
	session.perform_action(SessionAction.RESTART)
	assert service.stop_calls == 1
	old_request[5](OpponentMoveResult(old_request[3], old_request[6], old_request[4], "e7e5", "Medium", None))
	assert session.snapshot.move_uci == ()
	controller.close()


def test_engine_failure_pauses_session_and_retry_uses_new_request():
	settings = GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.WHITE,
		engine_options=EngineOptions(path="stockfish.exe"),
	)
	session = OfflineGameSession(settings)
	service = FakeService()
	controller = EngineOpponentController(session, service)
	session_events = []
	session.subscribe(session_events.append)
	session.request_move("e2e4", 0)
	first = service.requests[0]
	first[5](OpponentMoveResult(first[3], first[6], first[4], None, "Medium", "engine crashed"))
	assert session.snapshot.status is SessionStatus.ENGINE_ERROR
	assert any(isinstance(event, EngineError) for event in session_events)
	controller.retry()
	assert len(service.requests) == 2
	assert service.requests[1][6] != first[6]
	controller.close()


def test_opponent_controller_is_inert_for_local_human_games():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	service = FakeService()
	controller = EngineOpponentController(session, service)
	controller.start_if_engine_turn()
	assert service.requests == []
	controller.close()


def test_controller_cancel_stops_only_its_own_request():
	settings = GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.WHITE,
		engine_options=EngineOptions(path="stockfish.exe"),
	)
	session = OfflineGameSession(settings)
	service = FakeService()
	controller = EngineOpponentController(session, service)
	session.request_move("e2e4", 0)
	request_id = service.requests[0][6]

	assert controller.cancel() is True
	assert service.stopped_ids == [request_id]
	assert service.stop_calls == 1
	controller.close()


def test_cancelled_engine_result_requests_a_fresh_move_instead_of_stalling():
	settings = GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.WHITE,
		engine_options=EngineOptions(path="stockfish.exe"),
	)
	session = OfflineGameSession(settings)
	service = FakeService()
	controller = EngineOpponentController(session, service)
	session.request_move("e2e4", 0)
	first = service.requests[0]
	first[5](OpponentMoveResult(first[3], first[6], first[4], None, "Medium", cancelled=True))

	assert len(service.requests) == 2
	assert service.requests[1][6] != first[6]
	assert service.active_search_id == service.requests[1][6]
	controller.close()


def test_start_if_engine_turn_recovers_from_a_superseded_request():
	settings = GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.WHITE,
		engine_options=EngineOptions(path="stockfish.exe"),
	)
	session = OfflineGameSession(settings)
	service = FakeService()
	controller = EngineOpponentController(session, service)
	session.request_move("e2e4", 0)
	first_request = service.requests[0][6]
	service.active_search_id = "analysis-search"

	controller.start_if_engine_turn()

	assert len(service.requests) == 2
	assert service.requests[1][6] != first_request
	controller.close()


def test_superseded_opponent_search_always_delivers_a_terminal_result(tmp_path):
	class BlockingAnalysisEngine(FakeUciEngine):
		def __init__(self):
			super().__init__()
			self.analysis_entered = threading.Event()
			self.release_analysis = threading.Event()

		def analysis(self, *_args, **_kwargs):
			self.analysis_entered.set()
			self.release_analysis.wait(2)
			return type("Analysis", (), {
				"multipv": [{
					"score": chess.engine.PovScore(chess.engine.Cp(10), chess.WHITE),
					"pv": [chess.Move.from_uci("e2e4")],
				}],
				"wait": lambda _self, _timeout=None: None,
				"stop": lambda _self: None,
			})()

	engine = BlockingAnalysisEngine()
	service = _opponent_service(engine_factory=lambda *_args, **_kwargs: engine)
	# Occupy the single worker so the opponent request stays queued behind it.
	service.start_analysis(chess.STARTING_FEN, _options(tmp_path), position_id="position-1")
	assert engine.analysis_entered.wait(2)

	terminal = threading.Event()
	results = []

	def record(result):
		results.append(result)
		terminal.set()

	request_id = service.start_opponent_move(
		chess.STARTING_FEN,
		_options(tmp_path),
		EngineDifficulty.MEDIUM,
		session_id="game-1",
		position_revision=0,
		callback=record,
	)
	# Supersede the queued opponent request before its worker ever starts it.
	service.start_analysis(chess.STARTING_FEN, _options(tmp_path), position_id="position-2")
	engine.release_analysis.set()

	assert terminal.wait(2)
	assert results[0].request_id == request_id
	assert results[0].cancelled is True
	assert results[0].uci is None
	service.shutdown()

