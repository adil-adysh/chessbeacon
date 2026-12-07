import importlib
import time

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_jobs import AnalysisJobManager
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisResult,
	AnalysisStatus,
	EngineOptions,
	Variation,
)


def _exploration_types():
	try:
		module = importlib.import_module(
			"globalPlugins.accessibleLichess.accessible_lichess.engine.exploration"
		)
		return module.EngineExplorationService, module.ExplorationBudgets
	except (ImportError, AttributeError):
		pytest.fail("EngineExplorationService must stage bounded MultiPV searches", pytrace=False)


def _variation(rank: int, moves: tuple[str, ...], sans: tuple[str, ...], score: int) -> Variation:
	return Variation(rank, score, None, moves, sans, 18)


class ScriptedEngineService:
	def __init__(self, responses):
		self.responses = list(responses)
		self.calls = []
		self.active = False
		self.maximum_active = 0
		self.stopped = []
		self.pending_callback = None
		self.block = False

	def start_analysis(self, board, options, *, position_id, callback=None, use_cache=False, request_current=None):
		fen = board.fen()
		if self.active:
			raise AssertionError("overlapping engine calls")
		self.active = True
		self.maximum_active = max(self.maximum_active, 1)
		search_id = f"search-{len(self.calls) + 1}"
		self.calls.append((fen, options, position_id, search_id))
		if self.block:
			self.pending_callback = callback
			return search_id
		response = self.responses.pop(0)
		self.active = False
		if callback is not None:
			callback(
				AnalysisResult(
					fen=fen,
					search_id=search_id,
					position_id=position_id,
					depth=18,
					elapsed_ms=100,
					nodes=1000,
					variations=tuple(response),
					status=AnalysisStatus.COMPLETE,
				)
			)
		return search_id

	def stop_analysis(self, search_id=None):
		self.stopped.append(search_id)
		self.active = False
		return True

	def complete_blocked(self, variations=()):
		fen, _options, position_id, search_id = self.calls[-1]
		self.active = False
		self.pending_callback(
			AnalysisResult(
				fen=fen,
				search_id=search_id,
				position_id=position_id,
				depth=18,
				elapsed_ms=100,
				nodes=1000,
				variations=tuple(variations),
				status=AnalysisStatus.COMPLETE,
			)
		)


def _line_fixture():
	return [
		[
			_variation(1, ("e2e4",), ("e4",), 40),
			_variation(2, ("d2d4",), ("d4",), 20),
		],
		[
			_variation(1, ("d7d5",), ("d5",), 25),
			_variation(2, ("g8f6",), ("Nf6",), 15),
		],
		[_variation(1, ("c2c4", "e7e6"), ("c4", "e6"), 30)],
		[_variation(1, (), (), 31)],
	]


def test_line_rank_path_searches_each_position_and_scores_final_fen() -> None:
	EngineExplorationService, ExplorationBudgets = _exploration_types()
	engine = ScriptedEngineService(_line_fixture())
	results = []
	service = EngineExplorationService(engine)
	service.explore_line(
		BoardState().fen,
		"pgn:game:position-0",
		(2, 1),
		4,
		EngineOptions(multipv=12, pv_length=12, time_limit=30),
		budgets=ExplorationBudgets(per_stage_seconds=4, overall_seconds=30),
		authorize=lambda: True,
		is_current=lambda _position_id: True,
		callback=results.append,
	)

	assert [call[1].multipv for call in engine.calls] == [2, 1, 1, 1]
	assert [call[1].pv_length for call in engine.calls] == [12, 12, 2, 1]
	assert all(call[1].time_limit == 4 for call in engine.calls)
	assert engine.calls[0][0] == BoardState().fen
	assert engine.calls[1][0] == "rnbqkbnr/pppppppp/8/8/3P4/8/PPP1PPPP/RNBQKBNR b KQkq - 0 1"
	assert engine.calls[2][0] == "rnbqkbnr/ppp1pppp/8/3p4/3P4/8/PPP1PPPP/RNBQKBNR w KQkq - 0 2"
	line = results[0].lines[0]
	assert line.rank_path == (2, 1)
	assert line.rank == 2
	assert [(step.ply, step.variation.rank) for step in line.decisions] == [(1, 2), (2, 1), (3, 1)]
	assert line.decisions[1].fen == engine.calls[1][0]
	assert line.decisions[1].variation.score_cp == 25
	assert all(not decision.cache_hit for decision in line.decisions)
	assert line.uci_moves == ("d2d4", "d7d5", "c2c4", "e7e6")
	assert line.san_moves == ("d4", "d5", "c4", "e6")
	assert line.final_fen == engine.calls[3][0]
	assert line.score_cp == 31
	assert results[0].source_position_id == "pgn:game:position-0"
	assert results[0].complete
	assert engine.maximum_active == 1


def test_lines_use_only_returned_candidates_and_evaluate_each_final_position() -> None:
	EngineExplorationService, ExplorationBudgets = _exploration_types()
	engine = ScriptedEngineService(
		[
			[
				_variation(1, ("e2e4", "e7e5", "g1f3", "b8c6"), ("e4", "e5", "Nf3", "Nc6"), 40),
				_variation(2, ("d2d4", "d7d5", "c2c4", "e7e6"), ("d4", "d5", "c4", "e6"), 20),
			],
			[_variation(1, (), (), 55)],
			[_variation(1, (), (), -20)],
		]
	)
	results = []
	service = EngineExplorationService(engine)
	service.explore_lines(
		BoardState().fen,
		"pgn:game:root",
		4,
		4,
		EngineOptions(multipv=12, pv_length=12),
		budgets=ExplorationBudgets(),
		authorize=lambda: True,
		is_current=lambda _position_id: True,
		callback=results.append,
	)

	assert engine.calls[0][1].multipv == 4
	assert [line.rank_path for line in results[0].lines] == [(1,), (2,)]
	assert [line.score_cp for line in results[0].lines] == [55, -20]
	assert [len(line.uci_moves) for line in results[0].lines] == [4, 4]
	assert [line.final_fen for line in results[0].lines] == [engine.calls[1][0], engine.calls[2][0]]
	assert results[0].requested_count == 4
	assert results[0].available_count == 2
	assert not results[0].complete
	assert results[0].error is None


def test_short_continuation_returns_partial_line_with_actual_final_score() -> None:
	EngineExplorationService, ExplorationBudgets = _exploration_types()
	engine = ScriptedEngineService(
		[
			[_variation(1, ("e2e4",), ("e4",), 40)],
			[_variation(1, ("e7e5",), ("e5",), 25)],
			[_variation(1, (), (), 15)],
		]
	)
	results = []
	service = EngineExplorationService(engine)
	service.explore_line(
		BoardState().fen,
		"pgn:game:root",
		(1,),
		4,
		EngineOptions(),
		budgets=ExplorationBudgets(),
		authorize=lambda: True,
		is_current=lambda _position_id: True,
		callback=results.append,
	)

	line = results[0].lines[0]
	assert line.uci_moves == ("e2e4", "e7e5")
	assert line.final_fen == engine.calls[2][0]
	assert line.score_cp == 15
	assert not line.complete
	assert "2 of 4" in line.explanation


@pytest.mark.parametrize(
	("rank_path", "requested_plies"),
	[((5,), 4), ((1,) * 9, 9), ((1, 1), 1), ((1,), 21)],
)
def test_line_rejects_out_of_bounds_rank_path_and_length(rank_path, requested_plies) -> None:
	EngineExplorationService, ExplorationBudgets = _exploration_types()
	engine = ScriptedEngineService([])
	service = EngineExplorationService(engine)
	with pytest.raises(ValueError):
		service.explore_line(
			BoardState().fen,
			"source-position",
			rank_path,
			requested_plies,
			EngineOptions(),
			budgets=ExplorationBudgets(),
			authorize=lambda: True,
			is_current=lambda _position_id: True,
			callback=lambda _result: None,
		)
	assert engine.calls == []


def test_policy_change_between_explicit_ranks_stops_later_searches() -> None:
	EngineExplorationService, ExplorationBudgets = _exploration_types()
	engine = ScriptedEngineService(_line_fixture())
	results = []
	checks = 0

	def authorize():
		nonlocal checks
		checks += 1
		return checks == 1

	service = EngineExplorationService(engine)
	service.explore_line(
		BoardState().fen,
		"source-position",
		(2, 1),
		4,
		EngineOptions(),
		budgets=ExplorationBudgets(),
		authorize=authorize,
		is_current=lambda _position_id: True,
		callback=results.append,
	)

	assert len(engine.calls) == 1
	assert results == []


def test_illegal_engine_variation_is_rejected_without_fabricating_moves() -> None:
	EngineExplorationService, ExplorationBudgets = _exploration_types()
	engine = ScriptedEngineService([[_variation(1, ("e2e5",), ("e4",), 40)]])
	results = []
	service = EngineExplorationService(engine)
	service.explore_line(
		BoardState().fen,
		"source-position",
		(1,),
		2,
		EngineOptions(),
		budgets=ExplorationBudgets(),
		authorize=lambda: True,
		is_current=lambda _position_id: True,
		callback=results.append,
	)
	assert results[0].lines == ()
	assert "illegal" in results[0].error.lower()


def test_one_exploration_job_per_service_and_cancel_stops_search() -> None:
	EngineExplorationService, ExplorationBudgets = _exploration_types()
	engine = ScriptedEngineService([])
	engine.block = True
	results = []
	service = EngineExplorationService(engine)
	job_id = service.explore_line(
		BoardState().fen,
		"source-position",
		(1,),
		2,
		EngineOptions(),
		budgets=ExplorationBudgets(),
		authorize=lambda: True,
		is_current=lambda _position_id: True,
		callback=results.append,
	)
	with pytest.raises(RuntimeError, match="active exploration"):
		service.explore_lines(
			BoardState().fen,
			"another-position",
			2,
			4,
			EngineOptions(),
			budgets=ExplorationBudgets(),
			authorize=lambda: True,
			is_current=lambda _position_id: True,
			callback=lambda _result: None,
		)

	assert service.cancel(job_id)
	assert engine.stopped == ["search-1"]
	assert results == []
	assert not engine.active


def test_separate_orchestrators_cannot_overlap_on_shared_engine_service() -> None:
	EngineExplorationService, ExplorationBudgets = _exploration_types()
	engine = ScriptedEngineService([])
	engine.block = True
	first = EngineExplorationService(engine)
	second = EngineExplorationService(engine)
	first.explore_line(
		BoardState().fen, "one", (1,), 1, EngineOptions(), budgets=ExplorationBudgets(),
		authorize=lambda: True, is_current=lambda _position_id: True, callback=lambda _result: None,
	)
	with pytest.raises(RuntimeError, match="active exploration"):
		second.explore_lines(
			BoardState().fen, "two", 1, 1, EngineOptions(), budgets=ExplorationBudgets(),
			authorize=lambda: True, is_current=lambda _position_id: True, callback=lambda _result: None,
		)
	first.cancel()


def test_shared_manager_suppresses_superseded_exploration_callback() -> None:
	EngineExplorationService, ExplorationBudgets = _exploration_types()
	engine = ScriptedEngineService([])
	engine.block = True
	manager = AnalysisJobManager()
	service = EngineExplorationService(
		engine,
		job_manager=manager,
		workspace_id="workspace-exploration",
	)
	results = []
	job_id = service.explore_line(
		BoardState().fen,
		"source-position",
		(1,),
		1,
		EngineOptions(),
		budgets=ExplorationBudgets(),
		authorize=lambda: True,
		is_current=lambda _position_id: True,
		callback=results.append,
	)
	manager.begin("workspace-other", "source-other", "source-position", "offlineAnalysis")
	assert engine.stopped == ["search-1"]
	assert not engine.active

	engine.complete_blocked([_variation(1, ("e2e4",), ("e4",), 40)])

	assert manager.status(job_id).cancelled is True
	assert results == []


def test_depth_limited_stage_is_cancelled_at_per_stage_deadline() -> None:
	EngineExplorationService, ExplorationBudgets = _exploration_types()
	engine = ScriptedEngineService([])
	engine.block = True
	results = []
	service = EngineExplorationService(engine)
	service.explore_line(
		BoardState().fen,
		"source-position",
		(1,),
		2,
		EngineOptions(depth_limit=20),
		budgets=ExplorationBudgets(per_stage_seconds=0.02, overall_seconds=1),
		authorize=lambda: True,
		is_current=lambda _position_id: True,
		callback=results.append,
	)
	deadline = time.monotonic() + 1
	while not results and time.monotonic() < deadline:
		time.sleep(0.005)
	assert results
	assert results[0].error == "stage_timeout"
	assert engine.stopped == ["search-1"]


def test_overall_deadline_is_enforced_inside_a_stage() -> None:
	EngineExplorationService, ExplorationBudgets = _exploration_types()
	engine = ScriptedEngineService([])
	engine.block = True
	results = []
	service = EngineExplorationService(engine)
	service.explore_line(
		BoardState().fen,
		"source-position",
		(1,),
		2,
		EngineOptions(),
		budgets=ExplorationBudgets(per_stage_seconds=1, overall_seconds=0.02),
		authorize=lambda: True,
		is_current=lambda _position_id: True,
		callback=results.append,
	)
	deadline = time.monotonic() + 1
	while not results and time.monotonic() < deadline:
		time.sleep(0.005)
	assert results
	assert results[0].error == "overall_timeout"
	assert engine.stopped == ["search-1"]



def test_final_rank_reuses_sufficient_pv_before_leaf_evaluation():
	EngineExplorationService, _ = _exploration_types()
	engine = ScriptedEngineService([
		[_variation(1, ("e2e4", "e7e5", "g1f3", "b8c6"), ("e4", "e5", "Nf3", "Nc6"), 40)],
		[_variation(1, (), (), 21)],
	])
	results = []
	service = EngineExplorationService(engine)
	service.explore_line(
		BoardState().fen, "root", (1,), 4, EngineOptions(),
		authorize=lambda: True, is_current=lambda _: True, callback=results.append,
	)
	assert len(engine.calls) == 2
	assert results[0].lines[0].san_moves == ("e4", "e5", "Nf3", "Nc6")
	assert results[0].lines[0].score_cp == 21
	assert results[0].complete


def test_terminal_child_ends_line_without_another_engine_search():
	EngineExplorationService, _ = _exploration_types()
	engine = ScriptedEngineService([[_variation(1, ("d8h4",), ("Qh4#",), 0)]])
	results = []
	service = EngineExplorationService(engine)
	service.explore_line(
		"rnbqkbnr/pppp1ppp/8/4p3/6P1/5P2/PPPPP2P/RNBQKBNR b KQkq g3 0 2",
		"root", (1, 1), 4, EngineOptions(),
		authorize=lambda: True, is_current=lambda _: True, callback=results.append,
	)
	assert len(engine.calls) == 1
	assert results[0].lines[0].san_moves == ("Qh4#",)
	assert results[0].lines[0].terminal_result == "0-1"
	assert results[0].complete


@pytest.mark.parametrize("multiple", [False, True])
def test_pv_stops_at_automatic_draw_even_when_later_moves_are_legal(multiple):
	EngineExplorationService, _ = _exploration_types()
	engine = ScriptedEngineService([[_variation(1, ("a1a2", "h8g8"), ("Ra2", "Kg8"), 0)]])
	results = []
	service = EngineExplorationService(engine)
	explore = service.explore_lines if multiple else service.explore_line
	explore(
		"7k/8/8/8/8/8/8/R3K3 w - - 149 75", "root", 1 if multiple else (1,), 2, EngineOptions(),
		authorize=lambda: True, is_current=lambda _: True, callback=results.append,
	)
	assert len(engine.calls) == 1
	assert results[0].complete
	assert results[0].lines[0].uci_moves == ("a1a2",)
	assert results[0].lines[0].terminal_result == "1/2-1/2"


@pytest.mark.parametrize(
	("multiple", "selectors", "plies", "seconds"),
	[
		(False, (True,), 2, 1),
		(True, True, 2, 1),
		(False, (1,), True, 1),
		(False, (1,), "2", 1),
		(True, 1, 2, float("inf")),
		(True, 1, 2, float("nan")),
	],
)
def test_direct_exploration_rejects_invalid_limits_before_starting_engine(multiple, selectors, plies, seconds):
	EngineExplorationService, ExplorationBudgets = _exploration_types()
	engine = ScriptedEngineService([])
	service = EngineExplorationService(engine)
	try:
		explore = service.explore_lines if multiple else service.explore_line
		with pytest.raises(ValueError):
			explore(
				BoardState().fen, "root", selectors, plies, EngineOptions(),
				budgets=ExplorationBudgets(overall_seconds=seconds),
				authorize=lambda: True, is_current=lambda _: True, callback=lambda _: None,
			)
		assert not engine.calls
	finally:
		service.close()
