import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_jobs import AnalysisJobManager
from globalPlugins.accessibleLichess.accessible_lichess.application.diagnostics import DiagnosticKind
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.engine.controller import (
	DisplayedPositionAnalysisSource,
	EngineAnalysisController,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisRequestOrigin,
	AnalysisRequestType,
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

	def start_analysis(self, fen, options, *, position_id, callback, use_cache=False, progressive=False):
		self.starts.append((fen, options, position_id, callback, use_cache, progressive))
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
	assert service.starts[0][4] is True


def test_repeated_compatible_request_joins_the_current_search_without_stopping_it() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	options = EngineOptions(path="unused", multipv=3)
	first_id = engine_controller.start_analysis(options, callback=lambda _result: None)

	joined_id, started = engine_controller.request_analysis(
		EngineOptions(path="unused", multipv=2), callback=lambda _result: None,
		request_type=AnalysisRequestType.BEST_MOVE,
	)

	assert (joined_id, started) == (first_id, False)
	assert len(service.starts) == 1
	assert service.stop_calls == 0
	assert engine_controller.active_analysis_request.request_type is AnalysisRequestType.BEST_MOVE
	assert engine_controller.active_analysis_request.origin is AnalysisRequestOrigin.USER_QUERY
	assert engine_controller.active_analysis_request.target.position_id == controller.engine_position_snapshot()[1]
	assert engine_controller.active_analysis_request.target.workspace_revision == 0


def test_request_with_more_candidates_replaces_an_insufficient_active_search() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	engine_controller.start_analysis(EngineOptions(path="unused", multipv=3))

	search_id, started = engine_controller.request_analysis(EngineOptions(path="unused", multipv=4))

	assert started is True
	assert search_id == "search-2"
	assert len(service.starts) == 2
	assert service.starts[1][1].multipv == 4
	assert service.stop_calls == 1


def test_compatible_configuration_change_keeps_the_current_calculation() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	first_options = EngineOptions(path="unused", verbosity="intermediate")
	search_id = engine_controller.start_analysis(first_options)

	changed = engine_controller.configuration_changed(replace(first_options, verbosity="advanced"))

	assert changed is False
	assert engine_controller._active_search_id == search_id
	assert service.stop_calls == 0


def test_incompatible_configuration_change_restarts_auto_analysis() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	first_options = EngineOptions(path="old-engine.exe")
	new_options = EngineOptions(path="new-engine.exe")
	engine_controller.enable_auto_analysis(first_options, callback=lambda _result: None)

	changed = engine_controller.configuration_changed(new_options)

	assert changed is True
	assert len(service.starts) == 2
	assert service.stop_calls == 1
	assert service.starts[1][1] == new_options
	assert engine_controller.active_analysis_request.origin is AnalysisRequestOrigin.AUTOMATIC


def test_displayed_preview_is_an_independent_engine_target_and_stays_pinned() -> None:
	board = ChessController()
	service = FakeService()
	source = DisplayedPositionAnalysisSource(board)
	engine = EngineAnalysisController(source, service, source_identity="workspace:preview")
	preview_fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
	source.show_displayed_position(preview_fen, "preview:line:1:ply:1")
	search_id = engine.start_analysis(EngineOptions(path="unused"), callback=lambda _result: None)

	fen, _options, position_id, _callback, _cache, _progressive = service.starts[0]
	assert (fen, position_id) == (preview_fen, "preview:line:1:ply:1")
	assert engine.active_analysis_request.target.workspace_revision is None
	result = AnalysisResult(fen, search_id, position_id, 10, 20, None, (), AnalysisStatus.COMPLETE)
	assert engine.is_result_current(result)

	board.play_move("e2", "e4")
	assert service.stop_calls == 0, "source updates do not replace a pinned preview target"
	assert engine.is_result_current(result)

	source.show_displayed_position(board.fen, "preview:line:1:ply:2")
	assert service.stop_calls == 1
	assert not engine.is_result_current(result)
	source.restore_source_position()
	assert source.engine_position_snapshot() == board.engine_position_snapshot()
	engine.shutdown()
	source.close()


def test_position_change_cancels_search_and_rejects_its_result() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	search_id = engine_controller.start_analysis(EngineOptions(path="unused"), callback=lambda _result: None)
	fen, _options, position_id, _callback, _use_cache, _progressive = service.starts[0]
	assert fen == controller.fen
	result = AnalysisResult(fen, search_id, position_id, 1, 10, None, (), AnalysisStatus.COMPLETE)
	assert engine_controller.is_result_current(result)
	controller.play_move("e2", "e4")
	assert service.stop_calls == 1
	assert not engine_controller.is_result_current(result)


def test_redundant_same_target_position_notification_does_not_cancel_analysis() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	search_id = engine_controller.start_analysis(EngineOptions(path="unused"), callback=lambda _result: None)
	ticket = engine_controller.active_job_ticket

	controller.select_square("a2")

	assert engine_controller.active_job_ticket == ticket
	assert service.stop_calls == 0
	assert engine_controller.is_result_current(
		AnalysisResult(controller.fen, search_id, service.starts[0][2], 1, 10, None, (), AnalysisStatus.COMPLETE)
	)


def test_engine_reported_cancellation_is_not_recorded_as_worker_failure() -> None:
	class RecordingSink:
		def __init__(self):
			self.events = []

		def record(self, event):
			self.events.append(event)

	sink = RecordingSink()
	manager = AnalysisJobManager(diagnostic_sink=sink)
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service, job_manager=manager)
	results = []
	search_id = engine_controller.start_analysis(EngineOptions(path="unused"), callback=results.append)
	fen, _options, position_id, deliver, _use_cache, _progressive = service.starts[0]
	result = AnalysisResult(fen, search_id, position_id, 1, 1, None, (), AnalysisStatus.CANCELLED)

	deliver(result)

	ticket = engine_controller.active_job_ticket
	assert ticket is not None
	state = manager.status(ticket.job_id)
	assert state is not None
	assert state.cancelled is False
	assert state.completion.value == "cancelled"
	assert [event.kind for event in sink.events] == [
		DiagnosticKind.ANALYSIS_JOB_STARTED,
		DiagnosticKind.ANALYSIS_JOB_CANCELLED,
	]
	assert results == [result]
	assert engine_controller.is_result_current(result)


def test_canceled_search_callback_is_ignored_after_same_position_search_starts() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	results = []
	options = EngineOptions(path="unused")

	old_search_id = engine_controller.start_analysis(options, callback=results.append)
	old_fen, _old_options, old_position_id, old_callback, _use_cache, _progressive = service.starts[0]
	assert engine_controller.stop_analysis()
	new_search_id = engine_controller.start_analysis(options, callback=results.append)
	new_fen, _new_options, new_position_id, new_callback, _use_cache, _progressive = service.starts[1]
	assert new_fen == old_fen == controller.fen
	assert new_position_id == old_position_id
	new_result = AnalysisResult(
		new_fen, new_search_id, new_position_id, 1, 2, None, (), AnalysisStatus.COMPLETE
	)
	new_callback(new_result)
	old_callback(
		AnalysisResult(old_fen, old_search_id, old_position_id, 1, 1, None, (), AnalysisStatus.CANCELLED)
	)

	assert results == [new_result]
	assert engine_controller.is_result_current(new_result)


def test_enabled_auto_analysis_restarts_for_each_new_position_until_stopped() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	options = EngineOptions(path="unused")

	engine_controller.enable_auto_analysis(options, callback=lambda _result: None)
	assert engine_controller.auto_analysis_enabled
	assert len(service.starts) == 1
	assert engine_controller.active_analysis_request.request_type is AnalysisRequestType.AUTOMATIC_ANALYSIS
	assert engine_controller.active_analysis_request.origin is AnalysisRequestOrigin.AUTOMATIC

	controller.play_move("e2", "e4")
	assert service.stop_calls == 1
	assert len(service.starts) == 2
	assert service.starts[1][0] == controller.fen
	assert engine_controller.active_analysis_request.origin is AnalysisRequestOrigin.AUTOMATIC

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


def test_auto_analysis_resolves_provider_options_for_each_new_position() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	options = [EngineOptions(path="unused", threads=1)]
	engine_controller.enable_auto_analysis(lambda: options[0], callback=lambda _result: None)

	controller.play_move("e2", "e4")
	controller.play_move("e7", "e5")
	assert [start[1].threads for start in service.starts] == [1, 1, 1]

	options[0] = replace(options[0], threads=8)
	controller.play_move("g1", "f3")
	assert service.starts[-1][1].threads == 8
	assert engine_controller.auto_analysis_enabled


def test_provider_failure_disables_auto_analysis_without_starting_a_search() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	fail = [False]

	def provider() -> EngineOptions:
		if fail[0]:
			raise ValueError("settings became invalid")
		return EngineOptions(path="unused")

	engine_controller.enable_auto_analysis(provider, callback=lambda _result: None)
	assert len(service.starts) == 1

	fail[0] = True
	controller.play_move("e2", "e4")

	assert not engine_controller.auto_analysis_enabled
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
		def start_analysis(self, fen, options, *, position_id, callback, use_cache=False, progressive=False):
			search_id = super().start_analysis(
				fen, options, position_id=position_id, callback=callback,
				use_cache=use_cache, progressive=progressive,
			)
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
	events = []

	class Sink:
		def record(self, event):
			events.append(event)

	job_manager = AnalysisJobManager(diagnostic_sink=Sink())
	engine_controller = EngineAnalysisController(controller, service, job_manager=job_manager)
	engine_controller.start_analysis(EngineOptions(path="unused"), callback=lambda _result: None)
	controller.set_context(GameContext.ACTIVE_COMPETITIVE_GAME)
	assert service.stop_calls == 1
	assert any(event.reason_code == "authorization_revoked" for event in events)
	engine_controller.release()
	job_manager.close()


def test_position_change_cancellation_has_a_silent_structured_reason() -> None:
	service = FakeService()
	controller = ChessController()
	events = []

	class Sink:
		def record(self, event):
			events.append(event)

	job_manager = AnalysisJobManager(diagnostic_sink=Sink())
	engine_controller = EngineAnalysisController(controller, service, job_manager=job_manager)
	engine_controller.start_analysis(EngineOptions(path="unused"), callback=lambda _result: None)
	controller.play_move("e2", "e4")

	assert service.stop_calls == 1
	assert any(event.reason_code == "position_changed" for event in events)
	engine_controller.release()
	job_manager.close()


def test_context_change_during_search_registration_cancels_the_new_search() -> None:
	registration_barrier = threading.Barrier(2)

	class ContextChangingService(FakeService):
		def start_analysis(self, fen, options, *, position_id, callback, use_cache=False, progressive=False):
			search_id = super().start_analysis(
				fen, options, position_id=position_id, callback=callback,
				use_cache=use_cache, progressive=progressive,
			)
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


def test_account_activity_change_cancels_offline_search() -> None:
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(controller, service)
	results = []
	search_id = engine_controller.start_analysis(EngineOptions(path="unused"), callback=results.append)
	fen, _options, position_id, deliver, _use_cache, _progressive = service.starts[0]

	controller.policy_service.register_active_competitive_game("correspondence-game")
	result = AnalysisResult(fen, search_id, position_id, 8, 20, None, (), AnalysisStatus.COMPLETE)
	deliver(result)

	assert service.stop_calls == 1
	assert results == []


def test_puzzle_review_engine_is_revoked_when_shared_account_activity_changes() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import GameContext
	from globalPlugins.accessibleLichess.accessible_lichess.policies.service import PolicyService

	policy = PolicyService()
	first = ChessController(policy_service=policy)
	retained = ChessController(GameContext.COMPLETED_GAME_REVIEW, policy_service=policy)
	service = FakeService()
	engine_controller = EngineAnalysisController(retained, service)
	results = []
	search_id = engine_controller.start_analysis(EngineOptions(path="unused"), callback=results.append)
	fen, _options, position_id, deliver, _use_cache, _progressive = service.starts[0]

	first.register_active_competitive_game("remote-game")
	result = AnalysisResult(fen, search_id, position_id, 10, 30, None, (), AnalysisStatus.COMPLETE)
	deliver(result)

	assert service.stop_calls == 1
	assert results == []


def test_shared_job_manager_rejects_old_workspace_callback_at_the_same_fen() -> None:
	manager = AnalysisJobManager()
	service = FakeService()
	first_source = ChessController()
	second_source = ChessController()
	first_results = []
	second_results = []
	first = EngineAnalysisController(
		first_source,
		service,
		job_manager=manager,
		workspace_id="workspace-first",
		source_identity="offline:first",
	)
	second = EngineAnalysisController(
		second_source,
		service,
		job_manager=manager,
		workspace_id="workspace-second",
		source_identity="offline:second",
	)

	first_search = first.start_analysis(EngineOptions(path="unused"), callback=first_results.append)
	second_search = second.start_analysis(EngineOptions(path="unused"), callback=second_results.append)
	assert service.stop_calls == 1
	first_fen, _options, first_position, deliver_first, _first_cache, _first_progressive = service.starts[0]
	second_fen, _options, second_position, deliver_second, _second_cache, _second_progressive = service.starts[1]
	deliver_first(AnalysisResult(first_fen, first_search, first_position, 8, 20, None, (), AnalysisStatus.COMPLETE))
	deliver_second(AnalysisResult(second_fen, second_search, second_position, 9, 21, None, (), AnalysisStatus.COMPLETE))

	assert first_results == []
	assert len(second_results) == 1
	assert second_results[0].search_id == second_search


def test_workspace_close_invalidates_ticket_and_releases_its_engine_search() -> None:
	manager = AnalysisJobManager()
	service = FakeService()
	controller = ChessController()
	engine_controller = EngineAnalysisController(
		controller,
		service,
		job_manager=manager,
		workspace_id="workspace-close",
		source_identity="offline:close",
	)
	results = []
	search_id = engine_controller.start_analysis(EngineOptions(path="unused"), callback=results.append)
	fence = service.starts[0]

	engine_controller.close_workspace()
	fence[3](AnalysisResult(fence[0], search_id, fence[2], 8, 20, None, (), AnalysisStatus.COMPLETE))
	assert service.stop_calls == 1
	assert results == []

	engine_controller.stop_analysis()
	assert service.stop_calls == 1


def test_source_identity_provider_is_captured_for_each_job() -> None:
	service = FakeService()
	controller = ChessController()
	manager = AnalysisJobManager()
	current_source = ["pgn:review-1"]
	engine_controller = EngineAnalysisController(
		controller,
		service,
		job_manager=manager,
		workspace_id="workspace-source-change",
		source_identity=lambda: current_source[0],
	)
	engine_controller.start_analysis(EngineOptions(path="unused"))
	first = engine_controller.active_job_ticket
	current_source[0] = "spectator:game-2"
	engine_controller.start_analysis(EngineOptions(path="unused"))
	second = engine_controller.active_job_ticket

	assert first.source_identity == "pgn:review-1"
	assert second.source_identity == "spectator:game-2"


def test_source_identity_change_rejects_result_even_when_position_id_is_unchanged() -> None:
	service = FakeService()
	controller = ChessController()
	manager = AnalysisJobManager()
	current_source = ["pgn:review-1"]
	engine_controller = EngineAnalysisController(
		controller,
		service,
		job_manager=manager,
		source_identity=lambda: current_source[0],
	)
	results = []
	search_id = engine_controller.start_analysis(EngineOptions(path="unused"), callback=results.append)
	ticket = engine_controller.active_job_ticket
	fen, _options, position_id, deliver, _use_cache, _progressive = service.starts[0]
	current_source[0] = "pgn:review-2"

	deliver(AnalysisResult(fen, search_id, position_id, 8, 20, None, (), AnalysisStatus.COMPLETE))

	assert results == []
	assert ticket is not None
	assert manager.status(ticket.job_id).cancelled is True
	assert service.stop_calls == 1
	assert engine_controller.active_job_ticket is None


def test_source_identity_change_during_registration_cancels_ticket_and_stops_search() -> None:
	current_source = ["pgn:review-1"]
	manager = AnalysisJobManager()
	controller = ChessController()

	class SourceChangingService(FakeService):
		def start_analysis(self, fen, options, *, position_id, callback, use_cache=False, progressive=False):
			search_id = super().start_analysis(
				fen, options, position_id=position_id, callback=callback,
				use_cache=use_cache, progressive=progressive,
			)
			current_source[0] = "pgn:review-2"
			return search_id

	service = SourceChangingService()
	invalidated = []
	manager.subscribe_invalidations(
		lambda ticket: invalidated.append(manager.status(ticket.job_id))
	)
	engine_controller = EngineAnalysisController(
		controller,
		service,
		job_manager=manager,
		workspace_id="workspace-source-registration",
		source_identity=lambda: current_source[0],
	)

	search_id = engine_controller.start_analysis(EngineOptions(path="unused"))

	assert search_id == "search-1"
	assert engine_controller.active_job_ticket is None
	assert service.stop_calls == 1
	assert len(invalidated) == 1
	assert invalidated[0].cancelled is True
