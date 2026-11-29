from dataclasses import FrozenInstanceError

import pytest

from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisResult,
	AnalysisStatus,
	EngineErrorInfo,
	Variation,
)


def test_variation_and_analysis_result_are_immutable_and_structured() -> None:
	variation = Variation(rank=1, score_cp=40, mate=None, uci_moves=("g1f3",), san_moves=("Nf3",), depth=18)
	result = AnalysisResult(
		fen="startpos",
		search_id="search-1",
		position_id="position-1",
		depth=18,
		elapsed_ms=2000,
		nodes=1000,
		variations=(variation,),
		status=AnalysisStatus.COMPLETE,
	)
	assert variation.principal_variation == "Nf3"
	assert result.variations[0].score_cp == 40
	assert result.best_move_uci == "g1f3"
	assert result.best_move_san == "Nf3"
	with pytest.raises(FrozenInstanceError):
		result.depth = 19


def test_analysis_models_copy_mutable_move_and_variation_inputs_to_tuples() -> None:
	uci_moves = ["g1f3"]
	san_moves = ["Nf3"]
	variation = Variation(1, 0, None, uci_moves, san_moves, 1)
	result = AnalysisResult("fen", "search", "position", 1, 1, None, [variation], AnalysisStatus.COMPLETE)
	uci_moves.append("e2e4")
	san_moves.append("e4")
	assert variation.uci_moves == ("g1f3",)
	assert variation.san_moves == ("Nf3",)
	assert isinstance(result.variations, tuple)


def test_mate_score_is_kept_separate_from_centipawns() -> None:
	variation = Variation(rank=1, score_cp=None, mate=3, uci_moves=(), san_moves=(), depth=12)
	assert variation.mate == 3
	assert variation.score_cp is None


def test_error_information_has_machine_readable_code_and_message() -> None:
	error = EngineErrorInfo(code="startup_failed", message="Engine did not become ready")
	assert (error.code, error.message) == ("startup_failed", "Engine did not become ready")
