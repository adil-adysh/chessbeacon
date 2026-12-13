from __future__ import annotations

import queue
import threading

from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_jobs import (
	AnalysisCompletionState,
	AnalysisJobManager,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_orchestrator import (
	AnalysisOrchestrator,
	AnalysisResultDisposition,
)
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.engine.controller import EngineAnalysisController
from globalPlugins.accessibleLichess.accessible_lichess.engine.exploration import EngineExplorationService
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisRequest,
	AnalysisRequestOrigin,
	AnalysisRequestType,
	AnalysisResult,
	AnalysisStatus,
	AnalysisTarget,
	EngineOptions,
	ExplorationBudgets,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.service import EngineService
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import GameContext

FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


class _Engine:
	def __init__(self, *, complete_during_start: bool = False) -> None:
		self.complete_during_start = complete_during_start
		self.callback = None
		self.stopped = []
		self.starts = []
		self.progressive = False

	def start_analysis(self, fen, options, *, position_id, callback, use_cache=False, progressive=False):
		self.starts.append((fen, options, position_id))
		self.use_cache = use_cache
		self.progressive = progressive
		self.callback = callback
		if self.complete_during_start:
			callback(AnalysisResult(fen, "search-1", position_id, 1, 1, 1, (), AnalysisStatus.COMPLETE))
		return "search-1"

	def stop_analysis(self, search_id=None):
		self.stopped.append(search_id)
		return True


class _Exploration:
	def __init__(self) -> None:
		self.calls = []

	def explore_line(self, *args, **kwargs):
		self.calls.append(("line", args, kwargs))
		return "job-line"

	def explore_lines(self, *args, **kwargs):
		self.calls.append(("lines", args, kwargs))
		return "job-lines"


def test_start_buffers_synchronous_engine_callback_until_search_identity_is_registered() -> None:
	manager = AnalysisJobManager()
	engine = _Engine(complete_during_start=True)
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", engine, _Exploration())
	delivered = []

	ticket = orchestrator.start_branch_analysis(
		FEN,
		"position-1",
		None,
		source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS,
		policy_revision=0,
		deliver=lambda captured, result: delivered.append((captured, result)),
	)

	assert orchestrator.active_ticket == ticket
	assert orchestrator.active_search_id == "search-1"
	assert engine.use_cache is True
	assert engine.progressive is True
	assert len(delivered) == 1
	assert delivered[0][0] == ticket
	orchestrator.close()
	manager.close()


def test_pending_engine_query_intent_is_owned_by_the_shared_orchestrator() -> None:
	manager = AnalysisJobManager()
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", _Engine(), _Exploration())
	try:
		assert orchestrator.pending_engine_action is None
		orchestrator.set_pending_engine_action("best_move:4")
		assert orchestrator.pending_engine_action == "best_move:4"
		orchestrator.set_pending_engine_action(None)
		assert orchestrator.pending_engine_action is None
		try:
			orchestrator.set_pending_engine_action("")
		except ValueError:
			pass
		else:
			raise AssertionError("Empty pending actions should be rejected")
		orchestrator.set_pending_engine_action("evaluation")
		orchestrator.set_widened_candidate_rank(4)
		assert orchestrator.widened_candidate_rank == 4
		orchestrator.set_widened_candidate_rank(None)
		orchestrator.set_branch_analysis_auto_enabled(True)
		assert orchestrator.branch_analysis_auto_enabled is True
	finally:
		orchestrator.close()
		assert orchestrator.pending_engine_action is None
		assert orchestrator.branch_analysis_auto_enabled is False
		manager.close()


def test_ordinary_position_request_uses_orchestrator_entry_and_tracks_intent() -> None:
	class _PositionController:
		def __init__(self) -> None:
			self.active_analysis_request = None
			self.active_job_ticket = None
			self.call = None

		def request_analysis(self, options, **kwargs):
			self.call = (options, kwargs)
			self.active_analysis_request = AnalysisRequest(
				target=AnalysisTarget(
					workspace_id="workspace-1",
					source_identity="source-1",
					position_id="position-1",
					fen=FEN,
					authorization_context=GameContext.OFFLINE_ANALYSIS.value,
					policy_revision=0,
				),
				request_type=kwargs["request_type"],
				origin=kwargs["request_origin"],
				options=options,
				requested_rank=kwargs["requested_rank"],
			)
			return "search-position", True

	position_controller = _PositionController()
	manager = AnalysisJobManager()
	orchestrator = AnalysisOrchestrator(
		manager, "workspace-1", _Engine(), _Exploration(), position_controller=position_controller,
	)
	options = EngineOptions(path="stockfish.exe", multipv=4)
	search_id, started = orchestrator.request_position_analysis(
		options,
		request_type=AnalysisRequestType.CANDIDATE,
		request_origin=AnalysisRequestOrigin.USER_QUERY,
		requested_rank=4,
	)

	assert (search_id, started) == ("search-position", True)
	assert position_controller.call[0] == options
	assert position_controller.call[1]["requested_rank"] == 4
	assert orchestrator.active_position_request.request_type is AnalysisRequestType.CANDIDATE
	assert orchestrator.active_position_request.target.position_id == "position-1"
	orchestrator.close()
	manager.close()


def test_ordinary_position_request_tracks_real_target_invalidation() -> None:
	manager = AnalysisJobManager()
	engine = _Engine()
	position_controller = ChessController()
	controller = EngineAnalysisController(
		position_controller,
		engine,
		job_manager=manager,
		workspace_id="workspace-1",
		source_identity="source-1",
	)
	orchestrator = AnalysisOrchestrator(
		manager, "workspace-1", engine, _Exploration(), position_controller=controller,
	)
	orchestrator.request_position_analysis(EngineOptions(path="stockfish.exe"))
	position_id = position_controller.engine_position_snapshot()[1]
	assert orchestrator.active_position_request.target.position_id == position_id

	position_controller.play_move("e2", "e4")

	assert orchestrator.active_position_request is None
	orchestrator.close()
	controller.release()
	manager.close()


def test_orchestrator_accepts_only_current_ordinary_position_results() -> None:
	manager = AnalysisJobManager()
	engine = _Engine()
	position = ChessController()
	controller = EngineAnalysisController(
		position, engine, job_manager=manager, workspace_id="workspace-1", source_identity="source-1",
	)
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", engine, _Exploration(), controller)
	orchestrator.request_position_analysis(EngineOptions(path="stockfish.exe"))
	position_id = position.engine_position_snapshot()[1]
	result = AnalysisResult(FEN, "search-1", position_id, 1, 1, 1, (), AnalysisStatus.COMPLETE)
	engine.callback(result)

	assert orchestrator.accepts_position_result(result)
	assert not orchestrator.accepts_position_result(
		AnalysisResult(FEN, "search-1", position_id, 1, 1, 1, (), AnalysisStatus.PROVISIONAL)
	)

	position.play_move("e2", "e4")
	assert not orchestrator.accepts_position_result(result)
	orchestrator.close()
	controller.release()
	manager.close()


def test_cancel_before_callback_rejects_late_engine_result() -> None:
	manager = AnalysisJobManager()
	engine = _Engine()
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", engine, _Exploration())
	delivered = []
	ticket = orchestrator.start_branch_analysis(
		FEN,
		"position-1",
		None,
		source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS,
		policy_revision=0,
		deliver=lambda *args: delivered.append(args),
	)

	assert orchestrator.cancel() is True
	engine.callback(AnalysisResult(FEN, "search-1", "position-1", 1, 1, 1, (), AnalysisStatus.COMPLETE))

	assert delivered == []
	assert manager.status(ticket.job_id).completion is AnalysisCompletionState.PENDING
	assert manager.status(ticket.job_id).cancelled is True
	orchestrator.close()
	manager.close()


def test_compatible_branch_request_joins_search_and_routes_result_to_latest_query() -> None:
	manager = AnalysisJobManager()
	engine = _Engine()
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", engine, _Exploration())
	first_delivered = []
	second_delivered = []
	options = EngineOptions(path="stockfish.exe", multipv=3, time_limit=2.0)
	narrower_options = EngineOptions(path="stockfish.exe", multipv=2, time_limit=2.0)
	first_ticket = orchestrator.start_branch_analysis(
		FEN, "position-1", options, source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS, policy_revision=0,
		workspace_revision=9,
		deliver=lambda *args: first_delivered.append(args),
	)
	second_ticket = orchestrator.start_branch_analysis(
		FEN, "position-1", narrower_options, source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS, policy_revision=0,
		deliver=lambda *args: second_delivered.append(args),
		request_type=AnalysisRequestType.BEST_MOVE,
		request_origin=AnalysisRequestOrigin.USER_QUERY,
		workspace_revision=9,
	)
	result = AnalysisResult(FEN, "search-1", "position-1", 1, 1, 1, (), AnalysisStatus.COMPLETE)
	engine.callback(result)

	assert second_ticket == first_ticket
	assert len(engine.starts) == 1
	assert engine.stopped == []
	assert first_delivered == []
	assert second_delivered == [(first_ticket, result)]
	assert orchestrator.active_request.request_type is AnalysisRequestType.BEST_MOVE
	assert orchestrator.active_request.target.position_id == "position-1"
	assert orchestrator.active_request.target.authorization_context == GameContext.OFFLINE_ANALYSIS.value
	assert orchestrator.active_request.target.workspace_revision == 9
	orchestrator.close()
	manager.close()


def test_branch_request_widens_when_active_search_cannot_satisfy_candidate_count() -> None:
	manager = AnalysisJobManager()
	engine = _Engine()
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", engine, _Exploration())
	base = EngineOptions(path="stockfish.exe", multipv=3, time_limit=2.0)
	wider = EngineOptions(path="stockfish.exe", multipv=4, time_limit=2.0)
	first = orchestrator.start_branch_analysis(
		FEN, "position-1", base, source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS, policy_revision=0,
		deliver=lambda *_args: None,
	)
	second = orchestrator.start_branch_analysis(
		FEN, "position-1", wider, source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS, policy_revision=0,
		deliver=lambda *_args: None,
	)

	assert second != first
	assert len(engine.starts) == 2
	assert engine.starts[-1][1] == wider
	assert manager.status(first.job_id).cancelled is True
	orchestrator.close()
	manager.close()


def test_branch_request_does_not_join_when_workspace_revision_changes() -> None:
	manager = AnalysisJobManager()
	engine = _Engine()
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", engine, _Exploration())
	options = EngineOptions(path="stockfish.exe", multipv=3, time_limit=2.0)
	first = orchestrator.start_branch_analysis(
		FEN, "position-1", options, source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS, policy_revision=0,
		workspace_revision=1, deliver=lambda *_args: None,
	)
	second = orchestrator.start_branch_analysis(
		FEN, "position-1", options, source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS, policy_revision=0,
		workspace_revision=2, deliver=lambda *_args: None,
	)

	assert second != first
	assert len(engine.starts) == 2
	assert manager.status(first.job_id).cancelled is True
	orchestrator.close()
	manager.close()


def test_incompatible_configuration_cancels_the_active_branch_request() -> None:
	manager = AnalysisJobManager()
	engine = _Engine()
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", engine, _Exploration())
	old_options = EngineOptions(path="old-engine.exe")
	orchestrator.start_branch_analysis(
		FEN, "position-1", old_options,
		source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS,
		policy_revision=0,
		deliver=lambda *_args: None,
	)

	assert orchestrator.configuration_changed(EngineOptions(path="new-engine.exe")) is True
	assert orchestrator.active_request is None
	assert engine.stopped == ["search-1"]
	orchestrator.close()
	manager.close()


def test_branch_request_does_not_reuse_work_from_an_old_policy_revision() -> None:
	manager = AnalysisJobManager()
	engine = _Engine()
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", engine, _Exploration())
	options = EngineOptions(path="stockfish.exe", multipv=3, time_limit=2.0)
	first = orchestrator.start_branch_analysis(
		FEN, "position-1", options, source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS, policy_revision=4,
		deliver=lambda *_args: None,
	)
	second = orchestrator.start_branch_analysis(
		FEN, "position-1", options, source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS, policy_revision=5,
		deliver=lambda *_args: None,
	)

	assert second != first
	assert len(engine.starts) == 2
	assert engine.stopped == ["search-1"]
	assert manager.status(first.job_id).cancelled is True
	orchestrator.close()
	manager.close()


def test_branch_query_join_runs_one_engine_service_search(tmp_path) -> None:
	from tests.unit.test_engine_service import FakeEngine

	started = threading.Event()
	search_count = 0

	class RecordingEngine(FakeEngine):
		def analysis(self, board, limit, *, multipv=None):
			nonlocal search_count
			search_count += 1
			started.set()
			return super().analysis(board, limit, multipv=multipv)

	driver = RecordingEngine(block=True)
	engine_path = tmp_path / "stockfish.exe"
	engine_path.write_text("deterministic test engine")
	service = EngineService(
		engine_factory=lambda *_args, **_kwargs: driver,
		authorize=lambda: None,
	)
	exploration = EngineExplorationService(service)
	manager = AnalysisJobManager()
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", service, exploration)
	first_result, latest_result = queue.Queue(), queue.Queue()
	options = EngineOptions(path=str(engine_path), multipv=2, time_limit=1.0)
	kwargs = {
		"source_identity": "source-1",
		"authorization_context": GameContext.OFFLINE_ANALYSIS,
		"policy_revision": 0,
	}

	try:
		first_ticket = orchestrator.start_branch_analysis(
			FEN, "position-1", options,
			deliver=lambda _ticket, result: first_result.put(result), **kwargs,
		)
		assert started.wait(3), "the deterministic engine did not begin its search"
		search_handle = driver.analysis_handle
		second_ticket = orchestrator.start_branch_analysis(
			FEN, "position-1", options,
			deliver=lambda _ticket, result: latest_result.put(result), **kwargs,
		)
		result = latest_result.get(timeout=4)

		assert second_ticket == first_ticket
		assert search_count == 1
		assert driver.analysis_handle is search_handle
		assert first_result.empty()
		assert result.status is AnalysisStatus.COMPLETE
		assert orchestrator.accepts_result(
			first_ticket, result,
			expected_fen=FEN, expected_position_id="position-1",
			current_source_identity="source-1",
			authorization_context=GameContext.OFFLINE_ANALYSIS,
			policy_revision=0, authorized=True, source_current=True,
		) is AnalysisResultDisposition.ACCEPTED
	finally:
		orchestrator.close()
		manager.close()
		exploration.close()
		service.shutdown()


def test_accept_result_requires_captured_source_position_and_policy_revision() -> None:
	manager = AnalysisJobManager()
	engine = _Engine()
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", engine, _Exploration())
	delivered = []
	ticket = orchestrator.start_branch_analysis(
		FEN,
		"position-1",
		None,
		source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS,
		policy_revision=3,
		deliver=lambda *args: delivered.append(args),
	)
	result = AnalysisResult(FEN, "search-1", "position-1", 1, 1, 1, (), AnalysisStatus.COMPLETE)
	engine.callback(result)

	assert orchestrator.accepts_result(
		ticket,
		result,
		expected_fen=FEN,
		expected_position_id="position-1",
		current_source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS,
		policy_revision=3,
		authorized=True,
		source_current=True,
	) is AnalysisResultDisposition.ACCEPTED
	assert manager.status(ticket.job_id).completion is AnalysisCompletionState.SUCCEEDED

	second_ticket = orchestrator.start_branch_analysis(
		FEN,
		"position-1",
		None,
		source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS,
		policy_revision=3,
		deliver=lambda *args: delivered.append(args),
	)
	second_result = AnalysisResult(FEN, "search-1", "position-1", 1, 1, 1, (), AnalysisStatus.COMPLETE)
	engine.callback(second_result)
	assert orchestrator.accepts_result(
		second_ticket,
		second_result,
		expected_fen=FEN,
		expected_position_id="position-1",
		current_source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS,
		policy_revision=4,
		authorized=True,
		source_current=True,
	) is AnalysisResultDisposition.REJECTED
	assert manager.status(second_ticket.job_id).cancelled is True
	orchestrator.close()
	manager.close()


def test_completed_branch_result_survives_cursor_revisions_but_not_policy_changes() -> None:
	manager = AnalysisJobManager()
	engine = _Engine()
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", engine, _Exploration())
	options = EngineOptions(path="stockfish.exe", multipv=3)
	ticket = orchestrator.start_branch_analysis(
		FEN, "branch:node-1", options,
		source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS,
		policy_revision=7,
		workspace_revision=2,
		deliver=lambda *_args: None,
	)
	result = AnalysisResult(FEN, "search-1", "branch:node-1", 1, 1, 1, (), AnalysisStatus.COMPLETE)
	engine.callback(result)
	assert orchestrator.accepts_result(
		ticket, result,
		expected_fen=FEN, expected_position_id="branch:node-1",
		current_source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS,
		policy_revision=7, authorized=True, source_current=True,
	) is AnalysisResultDisposition.ACCEPTED

	assert orchestrator.is_branch_result_current(
		result, source_identity="source-1", position_id="branch:node-1", fen=FEN,
		authorization_context=GameContext.OFFLINE_ANALYSIS, policy_revision=7,
		options=options,
	)
	assert orchestrator.is_branch_result_current(
		result, source_identity="source-1", position_id="branch:node-1", fen=FEN,
		authorization_context=GameContext.OFFLINE_ANALYSIS, policy_revision=7,
		options=options,
	)
	assert not orchestrator.is_branch_result_current(
		result, source_identity="source-1", position_id="branch:node-1", fen=FEN,
		authorization_context=GameContext.OFFLINE_ANALYSIS, policy_revision=8,
		options=options,
	)
	orchestrator.close()
	manager.close()


def test_branch_provisional_result_keeps_job_open_for_final_result() -> None:
	manager = AnalysisJobManager()
	engine = _Engine()
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", engine, _Exploration())
	ticket = orchestrator.start_branch_analysis(
		FEN, "position-1", None,
		source_identity="source-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS,
		policy_revision=0,
		deliver=lambda *_args: None,
	)

	for status in (AnalysisStatus.PROVISIONAL, AnalysisStatus.COMPLETE):
		result = AnalysisResult(FEN, "search-1", "position-1", 1, 1, 1, (), status)
		assert orchestrator.accepts_result(
			ticket, result,
			expected_fen=FEN, expected_position_id="position-1",
			current_source_identity="source-1",
			authorization_context=GameContext.OFFLINE_ANALYSIS,
			policy_revision=0, authorized=True, source_current=True,
		) is AnalysisResultDisposition.ACCEPTED
		state = manager.status(ticket.job_id)
		assert state is not None
		assert state.completion is (
			AnalysisCompletionState.PENDING if status is AnalysisStatus.PROVISIONAL
			else AnalysisCompletionState.SUCCEEDED
		)
		if status is AnalysisStatus.PROVISIONAL:
			assert orchestrator.active_ticket == ticket

	orchestrator.close()
	manager.close()


def test_exploration_routes_to_existing_service_and_checks_job_identity() -> None:
	manager = AnalysisJobManager()
	exploration = _Exploration()
	orchestrator = AnalysisOrchestrator(manager, "workspace-1", _Engine(), exploration)
	callback = lambda _result: None
	budgets = ExplorationBudgets(per_stage_seconds=4, overall_seconds=30)
	kwargs = {
		"source_identity": "source-1",
		"authorization_context": GameContext.OFFLINE_ANALYSIS,
		"policy_revision": 0,
		"requested_plies": 4,
		"authorize": lambda: True,
		"is_current": lambda _position: True,
		"callback": callback,
		"budgets": budgets,
	}

	assert orchestrator.start_exploration(FEN, "position-1", None, line_count=3, **kwargs) == "job-lines"
	assert orchestrator.start_exploration(FEN, "position-1", None, rank_path=(1, 2), **kwargs) == "job-line"
	assert exploration.calls[0][0] == "lines"
	assert exploration.calls[0][1][2:4] == (3, 4)
	assert exploration.calls[0][2]["budgets"] == budgets
	assert exploration.calls[1][0] == "line"
	assert exploration.calls[1][1][2:4] == ((1, 2), 4)
	assert exploration.calls[1][2]["budgets"] == budgets
	assert orchestrator.exploration_job_is_current(
		"missing",
		source_identity="source-1",
		position_id="position-1",
		authorization_context=GameContext.OFFLINE_ANALYSIS,
		policy_revision=0,
		current=True,
	) is False
	orchestrator.close()
	manager.close()
