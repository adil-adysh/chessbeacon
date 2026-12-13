import queue
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace

import chess
import chess.engine
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.engine import service as engine_service
from globalPlugins.accessibleLichess.accessible_lichess.engine.exploration import EngineExplorationService
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisResult,
	AnalysisStatus,
	EngineDifficulty,
	EngineOptions,
	Variation,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.service import EngineService
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import (
	Capability,
	GameContext,
	PolicyError,
)


def test_default_engine_factory_suppresses_console_window_on_windows(monkeypatch):
	calls = []
	monkeypatch.setattr(engine_service.sys, "platform", "win32")
	monkeypatch.setattr(engine_service.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
	monkeypatch.setattr(
		engine_service.chess.engine.SimpleEngine,
		"popen_uci",
		lambda command, **kwargs: calls.append((command, kwargs)) or "engine",
	)
	factory = getattr(engine_service, "_default_engine_factory", None)
	assert factory is not None, "EngineService needs a Windows-aware default process launcher"

	assert factory("stockfish.exe", timeout=4.0) == "engine"
	assert calls == [("stockfish.exe", {"timeout": 4.0, "creationflags": 0x08000000})]


def test_default_engine_factory_preserves_default_process_options_off_windows(monkeypatch):
	calls = []
	monkeypatch.setattr(engine_service.sys, "platform", "linux")
	monkeypatch.setattr(
		engine_service.chess.engine.SimpleEngine,
		"popen_uci",
		lambda command, **kwargs: calls.append((command, kwargs)) or "engine",
	)
	factory = getattr(engine_service, "_default_engine_factory", None)
	assert factory is not None, "EngineService needs a reusable default process launcher"

	assert factory("stockfish", timeout=4.0) == "engine"
	assert calls == [("stockfish", {"timeout": 4.0})]


@dataclass
class Option:
	max: int


class FakeAnalysis:
	def __init__(self, infos: list[dict], *, block: bool = False, ignore_stop: bool = False):
		self.multipv = infos
		self.stopped = threading.Event()
		self.release = threading.Event()
		self.block = block
		self.ignore_stop = ignore_stop

	def wait(self) -> None:
		if self.block:
			self.release.wait(2)

	def stop(self) -> None:
		self.stopped.set()
		if not self.ignore_stop:
			self.release.set()


class FakeEngine:
	def __init__(self, *, multipv_max: int = 3, block: bool = False, multipv_supported: bool = True):
		self.options = {"Threads": Option(8), "Hash": Option(2048), "MultiPV": Option(multipv_max)}
		if not multipv_supported:
			self.options.pop("MultiPV")
		self.configured: dict[str, object] = {}
		self.closed = False
		self.quit_called = False
		self.block = block
		self.analysis_handle: FakeAnalysis | None = None
		self.analysis_multipv: int | None = None
		self.analysis_limit = None
		self.closed_event = threading.Event()
		self.returncode: Future[int] = Future()

	def ping(self) -> None:
		return None

	def configure(self, options: dict[str, object]) -> None:
		self.configured.update(options)

	def analysis(self, board, limit, *, multipv=None):
		self.analysis_multipv = multipv
		self.analysis_limit = limit
		infos = []
		for rank, move in enumerate(("e2e4", "d2d4", "g1f3"), start=1):
			if multipv is None and rank > 1:
				break
			if multipv is not None and rank > multipv:
				break
			infos.append(
				{
					"score": chess.engine.PovScore(chess.engine.Cp(40 - (rank - 1) * 20), chess.WHITE),
					"pv": [chess.Move.from_uci(move)],
					"depth": 18,
					"time": 0.1,
					"nodes": 500,
				}
			)
		block_this_search = self.block
		self.block = False
		self.analysis_handle = FakeAnalysis(infos, block=block_this_search)
		return self.analysis_handle

	def quit(self) -> None:
		self.quit_called = True

	def close(self) -> None:
		self.closed = True
		self.closed_event.set()
		if not self.returncode.done():
			self.returncode.set_result(0)


def _service(*args, **kwargs) -> EngineService:
	kwargs.setdefault("authorize", lambda: None)
	return EngineService(*args, **kwargs)


def _options(tmp_path, **kwargs) -> EngineOptions:
	path = tmp_path / "stockfish.exe"
	path.write_text("mock executable")
	return EngineOptions(path=str(path), **kwargs)


def test_service_fails_closed_without_authorization_guard(tmp_path) -> None:
	created = threading.Event()
	engine = FakeEngine()
	service = EngineService(engine_factory=lambda *_args, **_kwargs: (created.set(), engine)[1])
	try:
		with pytest.raises(PolicyError):
			service.start_analysis(chess.STARTING_FEN, _options(tmp_path), position_id="position-1")
		with pytest.raises(PolicyError):
			service.configure_engine(_options(tmp_path))
		assert not created.is_set()
	finally:
		service.shutdown()


def test_engine_opponent_fails_closed_without_offline_game_guard(tmp_path) -> None:
	created = threading.Event()
	engine = FakeEngine()
	service = EngineService(engine_factory=lambda *_args, **_kwargs: (created.set(), engine)[1])
	completed = threading.Event()
	results = []
	try:
		service.start_opponent_move(
			chess.STARTING_FEN,
			_options(tmp_path),
			"medium",
			session_id="game-1",
			position_revision=0,
			callback=lambda result: (results.append(result), completed.set()),
		)
		assert completed.wait(2)
		assert results[0].uci is None
		assert "offline-game authorization guard" in results[0].error
		assert not created.is_set()
	finally:
		service.shutdown()


def test_worker_rechecks_fair_play_policy_before_starting_search(tmp_path) -> None:
	controller = ChessController()
	entered_ping = threading.Event()
	release_ping = threading.Event()

	class GuardedEngine(FakeEngine):
		def ping(self) -> None:
			entered_ping.set()
			assert release_ping.wait(2)

	engine = GuardedEngine()
	service = _service(
		engine_factory=lambda *_args, **_kwargs: engine,
		authorize=lambda: controller.require_capability(Capability.ENGINE_RECOMMENDATIONS),
	)
	completed = threading.Event()
	results = []
	try:
		service.start_analysis(
			chess.STARTING_FEN,
			_options(tmp_path),
			position_id="position-1",
			callback=lambda result: (results.append(result), completed.set()),
		)
		assert entered_ping.wait(2)
		controller.set_context(GameContext.ACTIVE_COMPETITIVE_GAME)
		release_ping.set()
		assert completed.wait(2)
		assert engine.closed
		assert engine.analysis_handle is None
		assert results[0].status is AnalysisStatus.ERROR
	finally:
		release_ping.set()
		service.shutdown()


def _wait(future: Future, timeout: float = 2):
	return future.result(timeout=timeout)


def test_service_returns_genuine_multipv_with_san_and_white_perspective(tmp_path) -> None:
	engine = FakeEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	search_id = service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path),
		position_id="position-1",
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	result = results[0]
	assert result.search_id == search_id
	assert result.position_id == "position-1"
	assert result.status is AnalysisStatus.COMPLETE
	assert [variation.san_moves for variation in result.variations] == [("e4",), ("d4",), ("Nf3",)]
	assert [variation.score_cp for variation in result.variations] == [40, 20, 0]
	assert result.depth == 18
	assert result.nodes == 500
	assert engine.analysis_multipv == 3
	service.shutdown()


def test_depth_limit_takes_precedence_over_time_limit(tmp_path) -> None:
	engine = FakeEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path, time_limit=30, depth_limit=18, multipv=1),
		position_id="position-1",
		callback=lambda _result: completed.set(),
	)
	assert completed.wait(2)
	assert engine.analysis_limit.depth == 18
	assert engine.analysis_limit.time is None
	service.shutdown()


def test_service_keeps_mate_score_separate_from_centipawns(tmp_path) -> None:
	class MateEngine(FakeEngine):
		def analysis(self, board, limit, *, multipv=None):
			self.analysis_handle = FakeAnalysis(
				[{
					"score": chess.engine.PovScore(chess.engine.Mate(3), chess.WHITE),
					"pv": [chess.Move.from_uci("e2e4")],
				}]
			)
			return self.analysis_handle

	engine = MateEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path, multipv=1),
		position_id="position-1",
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	variation = results[0].variations[0]
	assert variation.mate == 3
	assert variation.score_cp is None
	assert variation.san_moves == ("e4",)
	assert results[0].depth is None
	service.shutdown()


def test_score_only_info_does_not_become_a_selectable_candidate(tmp_path) -> None:
	class ScoreOnlyEngine(FakeEngine):
		def analysis(self, board, limit, *, multipv=None):
			self.analysis_handle = FakeAnalysis(
				[{"score": chess.engine.PovScore(chess.engine.Mate(3), chess.WHITE)}]
			)
			return self.analysis_handle

	engine = ScoreOnlyEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path, multipv=1),
		position_id="position-1",
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	assert results[0].variations == ()
	assert results[0].best_move_uci is None
	assert results[0].nodes is None
	service.shutdown()


def test_black_perspective_score_is_stored_from_white_perspective_and_pv_length_is_limited(tmp_path) -> None:
	class BlackScoreEngine(FakeEngine):
		def analysis(self, board, limit, *, multipv=None):
			self.analysis_handle = FakeAnalysis(
				[
					{
						"score": chess.engine.PovScore(chess.engine.Cp(35), chess.BLACK),
						"pv": [chess.Move.from_uci("e2e4"), chess.Move.from_uci("e7e5")],
						"depth": 14,
					}
				]
			)
			return self.analysis_handle

	engine = BlackScoreEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path, multipv=1, pv_length=1),
		position_id="position-1",
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	variation = results[0].variations[0]
	assert variation.score_cp == -35
	assert variation.san_moves == ("e4",)
	assert variation.uci_moves == ("e2e4",)
	service.shutdown()


def test_engine_without_multipv_option_returns_one_line_without_inventing_candidates(tmp_path) -> None:
	engine = FakeEngine(multipv_supported=False)
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path, multipv=3),
		position_id="position-1",
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	assert len(results[0].variations) == 1
	assert engine.analysis_multipv is None
	service.shutdown()


def test_stop_analysis_stops_the_active_uci_search_and_reports_cancelled(tmp_path) -> None:
	engine = FakeEngine(block=True)
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path, multipv=1),
		position_id="position-1",
		callback=lambda result: (results.append(result), completed.set()),
	)
	deadline = time.monotonic() + 2
	while engine.analysis_handle is None and time.monotonic() < deadline:
		time.sleep(0.005)
	assert engine.analysis_handle is not None
	assert service.stop_analysis() is True
	assert engine.analysis_handle.stopped.wait(1)
	assert completed.wait(2)
	assert results[0].status is AnalysisStatus.CANCELLED
	service.shutdown()


def test_cancel_during_analysis_handle_creation_stops_new_handle(tmp_path) -> None:
	class CreatingEngine(FakeEngine):
		def __init__(self):
			super().__init__()
			self.creation_entered = threading.Event()
			self.release_creation = threading.Event()

		def analysis(self, board, limit, *, multipv=None):
			self.creation_entered.set()
			self.release_creation.wait(2)
			self.analysis_handle = FakeAnalysis([], block=True)
			return self.analysis_handle

	engine = CreatingEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path),
		position_id="position-1",
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert engine.creation_entered.wait(2)
	assert service.stop_analysis() is True
	engine.release_creation.set()
	assert completed.wait(2)
	assert engine.analysis_handle.stopped.is_set()
	assert results[0].status is AnalysisStatus.CANCELLED
	service.shutdown()


def test_search_deadline_force_closes_engine_and_returns_timeout_error(tmp_path) -> None:
	class StubbornEngine(FakeEngine):
		def analysis(self, board, limit, *, multipv=None):
			self.analysis_handle = FakeAnalysis([], block=True, ignore_stop=True)
			self.analysis_handle.release = self.closed_event
			return self.analysis_handle

	engine = StubbornEngine()
	service = _service(
		engine_factory=lambda *_args, **_kwargs: engine,
		max_search_seconds=0.02,
		shutdown_timeout=0.02,
	)
	completed = threading.Event()
	results = []
	service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path),
		position_id="position-1",
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	assert engine.closed
	assert results[0].status is AnalysisStatus.ERROR
	assert results[0].error.code == "search_timeout"
	service.shutdown()


def test_reconfiguration_restarts_one_owned_engine_and_shutdown_quits_it(tmp_path) -> None:
	engines: list[FakeEngine] = []

	def factory(*_args, **_kwargs):
		engine = FakeEngine()
		engines.append(engine)
		return engine

	service = _service(engine_factory=factory)
	_wait(service.configure_engine(_options(tmp_path)))
	other_path = tmp_path / "stockfish-2.exe"
	other_path.write_text("mock executable")
	_wait(service.configure_engine(EngineOptions(path=str(other_path))))
	assert len(engines) == 2
	assert engines[0].closed
	service.shutdown()
	assert engines[1].quit_called
	assert engines[1].closed


def test_missing_engine_path_reports_structured_error_without_starting_process(tmp_path) -> None:
	created = False

	def factory(*_args, **_kwargs):
		nonlocal created
		created = True
		raise AssertionError("engine must not start")

	service = _service(engine_factory=factory)
	completed = threading.Event()
	results = []
	service.start_analysis(
		chess.STARTING_FEN,
		EngineOptions(path=str(tmp_path / "missing.exe")),
		position_id="position-1",
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	assert created is False
	assert results[0].status is AnalysisStatus.ERROR
	assert results[0].error.code == "invalid_configuration"
	service.shutdown()


def test_engine_startup_timeout_is_returned_as_a_structured_error(tmp_path) -> None:
	service = _service(engine_factory=lambda *_args, **_kwargs: (_ for _ in ()).throw(TimeoutError("UCI startup timeout")))
	completed = threading.Event()
	results = []
	service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path),
		position_id="position-1",
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	assert results[0].status is AnalysisStatus.ERROR
	assert results[0].error.code == "engine_error"
	assert "timeout" in results[0].error.message
	service.shutdown()


def test_engine_advertised_option_bounds_are_enforced(tmp_path) -> None:
	engine = FakeEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path, threads=9),
		position_id="position-1",
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	assert results[0].status is AnalysisStatus.ERROR
	assert results[0].error.code == "invalid_configuration"
	assert engine.closed
	assert engine.returncode.done()
	service.shutdown()


def test_engine_option_configuration_failure_closes_the_unusable_process(tmp_path) -> None:
	class ConfigurationFailureEngine(FakeEngine):
		def configure(self, options: dict[str, object]) -> None:
			raise RuntimeError("engine rejected option")

	engine = ConfigurationFailureEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	results = []
	service.start_analysis(
		chess.STARTING_FEN,
		_options(tmp_path),
		position_id="position-1",
		callback=lambda result: (results.append(result), completed.set()),
	)
	assert completed.wait(2)
	assert results[0].status is AnalysisStatus.ERROR
	assert engine.closed
	assert engine.returncode.done()
	service.shutdown()


def test_engine_crash_is_cleaned_up_and_the_next_search_restarts_it(tmp_path) -> None:
	engines: list[FakeEngine] = []

	class CrashingEngine(FakeEngine):
		def analysis(self, board, limit, *, multipv=None):
			raise RuntimeError("engine process exited")

	def factory(*_args, **_kwargs):
		engine = CrashingEngine() if not engines else FakeEngine()
		engines.append(engine)
		return engine

	service = _service(engine_factory=factory)
	first_done = threading.Event()
	first_results = []
	options = _options(tmp_path)
	service.start_analysis(
		chess.STARTING_FEN,
		options,
		position_id="position-1",
		callback=lambda result: (first_results.append(result), first_done.set()),
	)
	assert first_done.wait(2)
	assert first_results[0].status is AnalysisStatus.ERROR
	assert engines[0].closed
	second_done = threading.Event()
	second_results = []
	service.start_analysis(
		chess.STARTING_FEN,
		options,
		position_id="position-1",
		callback=lambda result: (second_results.append(result), second_done.set()),
	)
	assert second_done.wait(2)
	assert second_results[0].status is AnalysisStatus.COMPLETE
	assert len(engines) == 2
	service.shutdown()


def test_rapid_new_search_stops_the_old_search_and_only_new_search_finishes_last(tmp_path) -> None:
	engine = FakeEngine(block=True)
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	first_done = threading.Event()
	second_done = threading.Event()
	results = []
	options = _options(tmp_path, multipv=1)
	first_id = service.start_analysis(
		chess.STARTING_FEN,
		options,
		position_id="position-1",
		callback=lambda result: (results.append(result), first_done.set()),
	)
	deadline = time.monotonic() + 2
	while engine.analysis_handle is None and time.monotonic() < deadline:
		time.sleep(0.005)
	second_id = service.start_analysis(
		chess.STARTING_FEN,
		options,
		position_id="position-2",
		callback=lambda result: (results.append(result), second_done.set()),
	)
	assert second_id != first_id
	assert first_done.wait(2)
	assert second_done.wait(2)
	assert {result.search_id: result.status for result in results} == {
		first_id: AnalysisStatus.CANCELLED,
		second_id: AnalysisStatus.COMPLETE,
	}
	service.shutdown()


def test_rapid_navigation_supersedes_twenty_targets_with_only_latest_search_running(tmp_path) -> None:
	release_search = threading.Event()

	class HeldAnalysis(FakeAnalysis):
		def wait(self) -> None:
			release_search.wait(3)

		def stop(self) -> None:
			self.stopped.set()

	class CountingEngine(FakeEngine):
		def __init__(self):
			super().__init__()
			self.analysis_calls = 0
			self.first_started = threading.Event()

		def analysis(self, board, limit, *, multipv=None):
			self.analysis_calls += 1
			if self.analysis_calls == 1:
				self.first_started.set()
			initial = super().analysis(board, limit, multipv=multipv)
			self.analysis_handle = HeldAnalysis(initial.multipv)
			return self.analysis_handle

	engine = CountingEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	results = []
	latest_finished = threading.Event()
	options = _options(tmp_path, multipv=1)

	def collect(result):
		results.append(result)
		if result.position_id == "position-19" and result.status is AnalysisStatus.COMPLETE:
			latest_finished.set()

	try:
		service.start_analysis(
			chess.STARTING_FEN, options, position_id="position-0", callback=collect,
		)
		assert engine.first_started.wait(2)
		assert engine.analysis_handle is not None
		for index in range(1, 20):
			service.start_analysis(
				chess.STARTING_FEN, options, position_id=f"position-{index}", callback=collect,
			)
		release_search.set()
		assert latest_finished.wait(3), "latest target did not finish"
		assert engine.analysis_calls == 2
		assert any(
			result.position_id == "position-19" and result.status is AnalysisStatus.COMPLETE
			for result in results
		)
		assert all(result.position_id in {"position-0", "position-19"} for result in results)
	finally:
		release_search.set()
		service.shutdown()


def test_shutdown_timeout_force_closes_the_engine_transport(tmp_path) -> None:
	class SlowQuitEngine(FakeEngine):
		def __init__(self):
			super().__init__()
			self.release_quit = threading.Event()

		def quit(self) -> None:
			self.release_quit.wait(2)

		def close(self) -> None:
			super().close()
			self.release_quit.set()

	engine = SlowQuitEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	service.configure_engine(_options(tmp_path)).result(timeout=2)
	service.shutdown(timeout=0.01)
	assert engine.closed
	assert engine.returncode.done()


def test_search_submission_and_shutdown_are_serialized_without_losing_process_cleanup(tmp_path) -> None:
	engine = FakeEngine()
	created = threading.Event()
	service = _service(engine_factory=lambda *_args, **_kwargs: (created.set(), engine)[1])
	original_submit = service._executor.submit
	submission_entered = threading.Event()
	release_submission = threading.Event()
	shutdown_entered = threading.Event()
	results = []

	def gated_submit(function, *args, **kwargs):
		if getattr(function, "__name__", "") == "_run_analysis":
			submission_entered.set()
			assert release_submission.wait(2)
		return original_submit(function, *args, **kwargs)

	service._executor.submit = gated_submit

	with ThreadPoolExecutor(max_workers=2) as executor:
		start_future = executor.submit(
			service.start_analysis,
			chess.STARTING_FEN,
			_options(tmp_path),
			position_id="position-1",
			callback=results.append,
		)
		assert submission_entered.wait(2)

		def shutdown() -> None:
			shutdown_entered.set()
			service.shutdown()

		shutdown_future = executor.submit(shutdown)
		assert shutdown_entered.wait(2)
		release_submission.set()
		start_future.result(timeout=2)
		shutdown_future.result(timeout=3)
	assert not created.is_set() or engine.closed
	assert not created.is_set() or engine.returncode.done()


def test_service_withholds_engine_results_when_policy_changes_during_search(tmp_path):
	controller = ChessController()
	engine = FakeEngine(block=True)
	service = _service(
		engine_factory=lambda *_args, **_kwargs: engine,
		authorize=lambda: controller.require_capability(Capability.ENGINE_RECOMMENDATIONS),
	)
	completed = threading.Event()
	results = []
	try:
		service.start_analysis(
			chess.STARTING_FEN, _options(tmp_path), position_id="position-1",
			callback=lambda result: (results.append(result), completed.set()),
		)
		deadline = time.monotonic() + 2
		while engine.analysis_handle is None and time.monotonic() < deadline:
			time.sleep(0.005)
		assert engine.analysis_handle is not None
		controller.set_context(GameContext.ACTIVE_COMPETITIVE_GAME)
		engine.analysis_handle.release.set()
		assert completed.wait(2)
		assert results[0].status is AnalysisStatus.ERROR
		assert not results[0].variations
	finally:
		service.shutdown()


def test_repeated_compatible_requests_reuse_search_and_rebind_identity(tmp_path):
	class CountingEngine(FakeEngine):
		searches = 0

		def analysis(self, board, limit, *, multipv=None):
			self.searches += 1
			return super().analysis(board, limit, multipv=multipv)

	engine = CountingEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	options = _options(tmp_path, multipv=2)
	results = []
	try:
		for position_id in ("original", "repeat"):
			completed = threading.Event()
			search_id = service.start_analysis(
				chess.STARTING_FEN, options, position_id=position_id,
				callback=lambda result, done=completed: (results.append(result), done.set()),
				use_cache=True,
			)
			assert completed.wait(2)
			assert results[-1].search_id == search_id
			assert results[-1].position_id == position_id
			assert results[-1].status == AnalysisStatus.COMPLETE
		assert engine.searches == 1
		assert results[0].variations == results[1].variations
		assert not results[0].cache_hit and results[1].cache_hit
		assert service.cache_counts() == (1, 1, 1)

		board = chess.Board()
		for san in ("Nf3", "Nf6", "Ng1", "Ng8"):
			board.push_san(san)
		for position in (board, board.fen()):
			completed = threading.Event()
			service.start_analysis(
				position, options, position_id="history",
				callback=lambda result, done=completed: (results.append(result), done.set()),
				use_cache=True,
			)
			assert completed.wait(2)
			assert results[-1].status is AnalysisStatus.COMPLETE
		assert engine.searches == 3
		assert service.cache_counts() == (1, 3, 3)
	finally:
		service.shutdown()


def test_foreground_search_preempts_prefetch_and_prefetch_cannot_preempt_it(tmp_path):
	engine = FakeEngine(block=True)
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	options = _options(tmp_path, multipv=1)
	try:
		service.configure_engine(options).result(timeout=2)
		board = chess.Board()
		assert service.try_prefetch(board, options, position_id="speculative", request_current=lambda: True)
		deadline = time.monotonic() + 2
		while engine.analysis_handle is None and time.monotonic() < deadline:
			time.sleep(0.005)
		active_handle = engine.analysis_handle
		assert active_handle is not None
		assert service.try_prefetch(board, options, position_id="duplicate", request_current=lambda: True) is None
		foreground = Future()
		service.start_analysis(board, options, position_id="foreground", callback=foreground.set_result)
		assert active_handle.stopped.wait(1)
		assert foreground.result(timeout=2).position_id == "foreground"
		assert service.cache_counts()[2] == 0
	finally:
		service.shutdown()


def test_prefetch_stops_when_its_position_or_policy_is_no_longer_current(tmp_path):
	engine = FakeEngine(block=True)
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	settings = _options(tmp_path, multipv=1)
	current = threading.Event()
	current.set()
	try:
		service.configure_engine(settings).result(timeout=2)
		ticket = service.try_prefetch(
			chess.Board(), settings, position_id="speculative", request_current=current.is_set,
		)
		assert ticket is not None
		deadline = time.monotonic() + 2
		while engine.analysis_handle is None and time.monotonic() < deadline:
			time.sleep(0.005)
		assert engine.analysis_handle is not None
		current.clear()
		assert engine.analysis_handle.stopped.wait(1)
		assert service.cache_counts()[2] == 0
	finally:
		service.shutdown()


def test_prefetch_positions_runs_sequentially_and_warms_distinct_positions(tmp_path):
	class CountingEngine(FakeEngine):
		def __init__(self):
			super().__init__()
			self.searches = 0

		def analysis(self, board, limit, *, multipv=None):
			self.searches += 1
			move = next(iter(board.legal_moves))
			info = {
				"score": chess.engine.PovScore(chess.engine.Cp(20), chess.WHITE),
				"pv": [move],
				"depth": 18,
				"time": 0.1,
				"nodes": 500,
			}
			self.analysis_handle = FakeAnalysis([info])
			return self.analysis_handle

	engine = CountingEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	options = _options(tmp_path, multipv=3, prefetch=True)
	positions = []
	for san in ("e4", "e5"):
		board = chess.Board() if not positions else positions[-1][0].copy(stack=True)
		board.push_san(san)
		positions.append((board, san))
	try:
		service.configure_engine(options).result(timeout=2)
		service.try_prefetch_positions(tuple(positions), options, request_current=lambda: True)
		deadline = time.monotonic() + 3
		while service.cache_counts()[2] < 2 and time.monotonic() < deadline:
			time.sleep(0.005)
		assert service.cache_counts()[2] == 2
		assert engine.searches == 2
		assert service.get_analysis_status().value == "complete"
	finally:
		service.shutdown()


def test_position_prefetch_remains_disabled_by_default(tmp_path):
	service = _service()
	options = _options(tmp_path)
	try:
		assert options.prefetch is False
		assert service.try_prefetch_positions(
			((chess.Board(), "position"),), options, request_current=lambda: True,
		) is None
		assert service.capabilities() is None
	finally:
		service.shutdown()


def test_prefetch_positions_stops_before_followup_when_owner_is_stale(tmp_path):
	class LegalMoveEngine(FakeEngine):
		def __init__(self, **kwargs):
			super().__init__(**kwargs)
			self.searches = 0

		def analysis(self, board, limit, *, multipv=None):
			move = next(iter(board.legal_moves))
			info = {
				"score": chess.engine.PovScore(chess.engine.Cp(20), chess.WHITE),
				"pv": [move],
				"depth": 18,
				"time": 0.1,
				"nodes": 500,
			}
			self.searches += 1
			self.analysis_handle = FakeAnalysis([info], block=self.block)
			self.block = False
			return self.analysis_handle

	engine = LegalMoveEngine(block=True)
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	options = _options(tmp_path, multipv=1, prefetch=True)
	current = threading.Event()
	current.set()
	first, second = chess.Board(), chess.Board()
	first.push_san("e4")
	second.push_san("d4")
	try:
		service.configure_engine(options).result(timeout=2)
		service.try_prefetch_positions(
			((first, "first"), (second, "second")), options, request_current=current.is_set,
		)
		deadline = time.monotonic() + 2
		while engine.analysis_handle is None and time.monotonic() < deadline:
			time.sleep(0.005)
		assert engine.analysis_handle is not None
		current.clear()
		engine.analysis_handle.release.set()
		deadline = time.monotonic() + 2
		while service.get_analysis_status().value != "idle" and time.monotonic() < deadline:
			time.sleep(0.005)
		assert engine.searches == 1
		assert service.cache_counts()[2] == 0
	finally:
		service.shutdown()


def test_completed_analysis_prefetches_candidate_preview_positions(tmp_path, monkeypatch):
	service = _service()
	options = _options(tmp_path, prefetch=True)
	result = AnalysisResult(
		fen=chess.STARTING_FEN,
		search_id="search",
		position_id="position",
		depth=20,
		elapsed_ms=50,
		nodes=1000,
		variations=(
			Variation(1, 20, None, ("e2e4", "e7e5"), (), 20),
			Variation(2, 10, None, ("d2d4",), (), 19),
			Variation(3, 0, None, ("g1f3",), (), 18),
		),
		status=AnalysisStatus.COMPLETE,
	)
	captured = []
	monkeypatch.setattr(
		service, "try_prefetch_positions",
		lambda positions, *_args, **_kwargs: captured.extend(positions) or "scheduled",
	)
	try:
		assert service.prefetch_completed_analysis(
			result, options, request_current=lambda: True,
		) == "scheduled"
		expected_boards = []
		for line in (("e2e4",), ("e2e4", "e7e5"), ("d2d4",), ("g1f3",)):
			board = chess.Board()
			for move in line:
				board.push_uci(move)
			expected_boards.append(board.fen())
		assert [board.fen() for board, _position_id in captured] == expected_boards
		assert [position_id for _board, position_id in captured] == [
			"position:pv:1", "position:pv:2", "position:candidate:2", "position:candidate:3",
		]
	finally:
		service.shutdown()


def test_compatible_in_flight_requests_have_independent_cancellation(tmp_path):
	engine = FakeEngine(block=True)
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	options = _options(tmp_path, multipv=1)
	first = Future()
	second = Future()
	try:
		first_id = service.start_analysis(
			chess.STARTING_FEN, options, position_id="first", callback=first.set_result, use_cache=True,
		)
		second_id = service.start_analysis(
			chess.STARTING_FEN, options, position_id="second", callback=second.set_result, use_cache=True,
		)
		assert first_id != second_id
		deadline = time.monotonic() + 2
		while engine.analysis_handle is None and time.monotonic() < deadline:
			time.sleep(0.005)
		handle = engine.analysis_handle
		assert handle is not None
		assert service.stop_analysis(first_id)
		assert first.result(timeout=2).status == AnalysisStatus.CANCELLED
		assert not handle.stopped.is_set()
		handle.release.set()
		result = second.result(timeout=2)
		assert result.position_id == "second"
		assert result.search_id == second_id
		assert result.status == AnalysisStatus.COMPLETE
		assert engine.analysis_handle is handle
	finally:
		service.shutdown()


def test_node_budget_is_sent_to_uci_without_a_time_limit(tmp_path) -> None:
	engine = FakeEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	result = Future()
	try:
		service.start_analysis(
			chess.STARTING_FEN, _options(tmp_path, node_limit=50_000),
			position_id="root", callback=result.set_result,
		)
		assert result.result(timeout=2).status == AnalysisStatus.COMPLETE
		assert engine.analysis_limit.nodes == 50_000
		assert engine.analysis_limit.time is None
	finally:
		service.shutdown()


def test_progressive_analysis_reports_throttled_previews_then_the_final_ranking(tmp_path):
	class StreamingAnalysis(FakeAnalysis):
		def __iter__(self):
			yield {**self.multipv[0], "depth": 2}
			yield {**self.multipv[0], "depth": 4}
			yield {**self.multipv[0], "depth": 6}

	class StreamingEngine(FakeEngine):
		def analysis(self, board, limit, *, multipv=None):
			initial = super().analysis(board, limit, multipv=multipv)
			return StreamingAnalysis(initial.multipv)

	engine = StreamingEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	finished = threading.Event()
	results = []

	def collect(result):
		results.append(result)
		if result.status is AnalysisStatus.COMPLETE:
			finished.set()

	try:
		search_id = service.start_analysis(
			chess.STARTING_FEN, _options(tmp_path, multipv=2),
			position_id="root", callback=collect, progressive=True,
		)
		assert finished.wait(2)
		assert [result.status for result in results] == [
			AnalysisStatus.PROVISIONAL, AnalysisStatus.PROVISIONAL, AnalysisStatus.COMPLETE,
		]
		assert results[0].depth == 4
		assert results[1].depth == 6
		assert len(results[0].variations) == 1
		assert len(results[1].variations) == 1
		assert len(results[2].variations) == 2
		assert all(result.search_id == search_id for result in results)
	finally:
		service.shutdown()


def test_progressive_single_flight_keeps_each_subscriber_until_final_result(tmp_path):
	entered = threading.Event()
	release_updates = threading.Event()

	class StreamingAnalysis(FakeAnalysis):
		def __iter__(self):
			entered.set()
			assert release_updates.wait(2)
			yield {**self.multipv[0], "depth": 4}
			yield {**self.multipv[0], "depth": 6}

	class StreamingEngine(FakeEngine):
		def analysis(self, board, limit, *, multipv=None):
			initial = super().analysis(board, limit, multipv=multipv)
			self.analysis_handle = StreamingAnalysis(initial.multipv)
			return self.analysis_handle

	engine = StreamingEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	first_results, second_results = queue.Queue(), queue.Queue()
	options = _options(tmp_path, multipv=2)
	try:
		first_id = service.start_analysis(
			chess.STARTING_FEN, options, position_id="first",
			callback=first_results.put, use_cache=True, progressive=True,
		)
		assert entered.wait(2)
		second_id = service.start_analysis(
			chess.STARTING_FEN, options, position_id="second",
			callback=second_results.put, use_cache=True, progressive=True,
		)
		assert second_id != first_id
		release_updates.set()
		first = [first_results.get(timeout=2) for _ in range(3)]
		second = [second_results.get(timeout=2) for _ in range(3)]
		assert [result.status for result in first] == [
			AnalysisStatus.PROVISIONAL, AnalysisStatus.PROVISIONAL, AnalysisStatus.COMPLETE,
		]
		assert [result.status for result in second] == [
			AnalysisStatus.PROVISIONAL, AnalysisStatus.PROVISIONAL, AnalysisStatus.COMPLETE,
		]
		assert all(result.search_id == first_id and result.position_id == "first" for result in first)
		assert all(result.search_id == second_id and result.position_id == "second" for result in second)
	finally:
		release_updates.set()
		service.shutdown()



def test_active_exploration_stops_if_preview_cursor_changes(tmp_path):
	engine = FakeEngine(block=True)
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	exploration = EngineExplorationService(service)
	cursor_current = threading.Event()
	cursor_current.set()
	results = []

	try:
		exploration.explore_line(
			chess.STARTING_FEN, "preview", (1,), 2, _options(tmp_path),
			authorize=lambda: True, is_current=lambda _: cursor_current.is_set(), callback=results.append,
		)
		deadline = time.monotonic() + 2
		while engine.analysis_handle is None and time.monotonic() < deadline:
			time.sleep(0.005)
		assert engine.analysis_handle is not None
		cursor_current.clear()
		assert engine.analysis_handle.stopped.wait(1)
		deadline = time.monotonic() + 2
		while service.get_analysis_status() is AnalysisStatus.STOPPING and time.monotonic() < deadline:
			time.sleep(0.005)
		assert service.get_analysis_status() is AnalysisStatus.CANCELLED
		assert not results
	finally:
		exploration.close()


@dataclass
class StrengthOption:
	minimum: int | None = None
	maximum: int | None = None
	default: object = None


class StrengthEngine(FakeEngine):
	"""Fake engine that advertises the strength options ChessBeacon configures."""

	def __init__(self) -> None:
		super().__init__()
		self.options.update({
			"UCI_LimitStrength": StrengthOption(default=False),
			"UCI_Elo": StrengthOption(1200, 2400, 2400),
			"Skill Level": StrengthOption(0, 20, 20),
		})
		self.play_limit = None

	def play(self, board, limit):
		self.play_limit = limit
		move = chess.Move.from_uci("e2e4" if board.turn else "e7e5")
		return type("PlayResult", (), {"move": move})()


def test_analysis_restores_unrestricted_strength_after_engine_opponent_move(tmp_path):
	engine = StrengthEngine()
	service = _service(
		engine_factory=lambda *_args, **_kwargs: engine,
		authorize_opponent=lambda: None,
	)
	opponent_done = threading.Event()
	analysis_done = threading.Event()
	analysis_results = []
	try:
		service.start_opponent_move(
			chess.STARTING_FEN,
			_options(tmp_path),
			EngineDifficulty.BEGINNER,
			session_id="game-1",
			position_revision=0,
			callback=lambda _result: opponent_done.set(),
		)
		assert opponent_done.wait(2)
		assert engine.configured["UCI_LimitStrength"] is True

		service.start_analysis(
			chess.STARTING_FEN,
			_options(tmp_path),
			position_id="analysis-1",
			callback=lambda result: (analysis_results.append(result), analysis_done.set()),
		)
		assert analysis_done.wait(2)
		assert analysis_results[0].status is AnalysisStatus.COMPLETE
		assert engine.configured["UCI_LimitStrength"] is False
		assert engine.configured["Skill Level"] == 20
		assert engine.configured["UCI_Elo"] == 2400
	finally:
		service.shutdown()


def test_capabilities_report_requested_options_the_engine_does_not_advertise(tmp_path):
	class MinimalEngine(FakeEngine):
		def __init__(self) -> None:
			super().__init__()
			self.options = {}

	engine = MinimalEngine()
	service = _service(engine_factory=lambda *_args, **_kwargs: engine)
	completed = threading.Event()
	try:
		service.start_analysis(
			chess.STARTING_FEN,
			_options(tmp_path, threads=4, hash_mb=128),
			position_id="analysis-1",
			callback=lambda _result: completed.set(),
		)
		assert completed.wait(2)
		capabilities = service.capabilities()
		assert capabilities is not None
		assert capabilities.unsupported_requested == frozenset({"Threads", "Hash"})
		assert capabilities.multipv_supported is False
	finally:
		service.shutdown()


def test_analysis_cache_key_distinguishes_strength_profiles():
	options = EngineOptions(time_limit=2)

	analysis_key = EngineService._cache_key(chess.Board(), options, strength_profile="analysis")
	restricted_key = EngineService._cache_key(chess.Board(), options, strength_profile="restricted")

	assert analysis_key is not None and restricted_key is not None
	assert analysis_key != restricted_key


def test_analysis_cache_key_ignores_presentation_but_not_engine_resources():
	board = chess.Board()
	base = EngineOptions(time_limit=2, threads=1, verbosity="standard", prefetch=False)

	assert EngineService._cache_key(board, base) == EngineService._cache_key(
		board, replace(base, verbosity="detailed", prefetch=True),
	)
	assert EngineService._cache_key(board, base) != EngineService._cache_key(
		board, replace(base, threads=2),
	)


def test_changed_engine_executable_replaces_the_process_and_clears_the_cache(tmp_path):
	engines = []

	def factory(*_args, **_kwargs):
		engine = FakeEngine()
		engines.append(engine)
		return engine

	service = _service(engine_factory=factory)
	first = _options(tmp_path, time_limit=2)
	other_path = tmp_path / "stockfish-2.exe"
	other_path.write_text("mock executable")
	second = replace(first, path=str(other_path))
	try:
		for options in (first, second):
			completed = threading.Event()
			service.start_analysis(
				chess.STARTING_FEN,
				options,
				position_id="analysis-1",
				callback=lambda _result, done=completed: done.set(),
				use_cache=True,
			)
			assert completed.wait(2)

		assert len(engines) == 2
		assert engines[0].closed
		hits, misses, entries = service.cache_counts()
		assert (hits, misses, entries) == (0, 2, 1)
	finally:
		service.shutdown()
