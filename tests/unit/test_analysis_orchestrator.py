from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_jobs import (
	AnalysisCompletionState,
	AnalysisJobManager,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_orchestrator import (
	AnalysisOrchestrator,
	AnalysisResultDisposition,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisResult,
	AnalysisStatus,
	ExplorationBudgets,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import GameContext

FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


class _Engine:
	def __init__(self, *, complete_during_start: bool = False) -> None:
		self.complete_during_start = complete_during_start
		self.callback = None
		self.stopped = []

	def start_analysis(self, fen, _options, *, position_id, callback):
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
	assert len(delivered) == 1
	assert delivered[0][0] == ticket
	orchestrator.close()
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
