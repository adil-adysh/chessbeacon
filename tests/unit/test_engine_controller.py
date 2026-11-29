import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.engine.controller import EngineAnalysisController
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisResult,
	AnalysisStatus,
	EngineOptions,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import GameContext, PolicyError


class FakeService:
	def __init__(self):
		self.starts = []
		self.stop_calls = 0
		self.stopped_ids = []

	def start_analysis(self, fen, options, *, position_id, callback):
		self.starts.append((fen, options, position_id, callback))
		return f"search-{len(self.starts)}"

	def stop_analysis(self, search_id=None):
		self.stop_calls += 1
		self.stopped_ids.append(search_id)
		return True

	def shutdown(self):
		return None


def test_direct_engine_controller_call_checks_competitive_capability_first() -> None:
	service = FakeService()
	controller = ChessController(context=GameContext.ACTIVE_COMPETITIVE_GAME)
	engine_controller = EngineAnalysisController(controller, service)
	with pytest.raises(PolicyError):
		engine_controller.start_analysis(EngineOptions(path="unused"), callback=lambda _result: None)
	assert service.starts == []
	assert service.stop_calls == 0


@pytest.mark.parametrize("context", [GameContext.OFFLINE_ANALYSIS, GameContext.COMPLETED_GAME_REVIEW])
def test_allowed_contexts_can_start_engine_analysis(context: GameContext) -> None:
	service = FakeService()
	controller = ChessController(context=context)
	engine_controller = EngineAnalysisController(controller, service)
	engine_controller.start_analysis(EngineOptions(path="unused"), callback=lambda _result: None)
	assert len(service.starts) == 1


def test_position_change_cancels_search_and_rejects_its_result() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	search_id = engine_controller.start_analysis(EngineOptions(path="unused"), callback=lambda _result: None)
	fen, _options, position_id, _callback = service.starts[0]
	assert fen == controller.fen
	result = AnalysisResult(fen, search_id, position_id, 1, 10, None, (), AnalysisStatus.COMPLETE)
	assert engine_controller.is_result_current(result)
	controller.play_move("e2", "e4")
	assert service.stop_calls == 1
	assert not engine_controller.is_result_current(result)


def test_enabled_auto_analysis_restarts_for_each_new_position_until_stopped() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	options = EngineOptions(path="unused")

	engine_controller.enable_auto_analysis(options, callback=lambda _result: None)
	assert engine_controller.auto_analysis_enabled
	assert len(service.starts) == 1

	controller.play_move("e2", "e4")
	assert service.stop_calls == 1
	assert len(service.starts) == 2
	assert service.starts[1][0] == controller.fen

	engine_controller.stop_analysis()
	controller.play_move("e7", "e5")
	assert not engine_controller.auto_analysis_enabled
	assert len(service.starts) == 2


def test_auto_analysis_disables_itself_when_position_enters_competitive_context() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	engine_controller.enable_auto_analysis(EngineOptions(path="unused"), callback=lambda _result: None)

	controller.set_context(GameContext.ACTIVE_COMPETITIVE_GAME)

	assert not engine_controller.auto_analysis_enabled
	assert service.stop_calls == 1
	assert len(service.starts) == 1


def test_pgn_navigation_cancels_engine_search_and_invalidates_snapshot() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	search_id = engine_controller.start_analysis(EngineOptions(path="unused"), callback=lambda _result: None)
	controller.load_pgn('[Event "Test"]\n\n1. e4 e5 *')
	assert service.stop_calls == 1
	controller.next_move()
	assert service.stop_calls == 1
	result = AnalysisResult(
		service.starts[0][0], search_id, service.starts[0][2], 1, 1, None, (), AnalysisStatus.COMPLETE
	)
	assert not engine_controller.is_result_current(result)


def test_synchronous_service_completion_is_delivered_after_search_id_is_registered() -> None:
	class ImmediateService(FakeService):
		def start_analysis(self, fen, options, *, position_id, callback):
			search_id = super().start_analysis(fen, options, position_id=position_id, callback=callback)
			callback(AnalysisResult(fen, search_id, position_id, 1, 1, None, (), AnalysisStatus.COMPLETE))
			return search_id

	service = ImmediateService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	results = []
	search_id = engine_controller.start_analysis(EngineOptions(path="unused"), callback=results.append)
	assert len(results) == 1
	assert results[0].search_id == search_id
	assert engine_controller.is_result_current(results[0])


def test_competitive_context_transition_cancels_active_analysis() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	engine_controller.start_analysis(EngineOptions(path="unused"), callback=lambda _result: None)
	controller.set_context(GameContext.ACTIVE_COMPETITIVE_GAME)
	assert service.stop_calls == 1


def test_context_change_during_search_registration_cancels_the_new_search() -> None:
	registration_barrier = threading.Barrier(2)

	class ContextChangingService(FakeService):
		def start_analysis(self, fen, options, *, position_id, callback):
			search_id = super().start_analysis(fen, options, position_id=position_id, callback=callback)
			registration_barrier.wait(timeout=2)
			controller.set_context(GameContext.ACTIVE_COMPETITIVE_GAME)
			return search_id

	service = ContextChangingService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	results = []
	with ThreadPoolExecutor(max_workers=1) as executor:
		future = executor.submit(
			engine_controller.start_analysis,
			EngineOptions(path="unused"),
			callback=results.append,
		)
		registration_barrier.wait(timeout=2)
		assert future.result(timeout=2) == "search-1"
	assert service.stop_calls == 1
	assert engine_controller._active_search_id is None
	assert results == []
