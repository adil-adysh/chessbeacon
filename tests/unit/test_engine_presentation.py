from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.engine import presentation
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import Variation
from globalPlugins.accessibleLichess.accessible_lichess.engine.presentation import (
	format_engine_error,
	format_variation,
	speak_san_move,
)


def test_minimal_and_standard_speech_report_real_white_perspective_score() -> None:
	variation = Variation(1, 40, None, ("g1f3",), ("Nf3",), 18)
	assert format_variation(variation, "minimal") == "knight to f3, plus 0.4 for White."
	assert format_variation(variation) == "First choice: knight to f3. White advantage, 0.4 pawns."


def test_detailed_speech_includes_depth_and_complete_principal_variation() -> None:
	variation = Variation(2, -20, None, ("d2d4", "d7d5"), ("d4", "d5"), 16)
	assert format_variation(variation, "detailed") == (
		"Second choice: pawn to d4. Black advantage, 0.2 pawns. Depth 16. "
		"Principal variation: pawn to d4, pawn to d5."
	)


def test_candidate_lookup_returns_requested_rank_without_reordering_engine_lines() -> None:
	variations = (
		Variation(1, 40, None, ("g1f3",), ("Nf3",), 18),
		Variation(2, -20, None, ("d2d4",), ("d4",), 16),
	)

	assert presentation.variation_by_rank(variations, 2) is variations[1]
	assert presentation.variation_by_rank(variations, 3) is None


def test_mate_is_announced_explicitly_without_converting_to_pawns() -> None:
	variation = Variation(1, None, 3, ("g1f3",), ("Nf3",), 12)
	assert format_variation(variation) == "First choice: knight to f3. mate in 3 for White."


def test_format_evaluation_announces_pawns_mates_and_missing_score() -> None:
	formatter = getattr(presentation, "format_evaluation", None)
	assert callable(formatter)
	assert formatter(Variation(1, 40, None, ("g1f3",), ("Nf3",), 18)) == "White advantage, 0.4 pawns."
	assert formatter(Variation(1, None, -2, ("g1f3",), ("Nf3",), 18)) == "Mate in 2 for Black."
	assert formatter(Variation(1, None, None, ("g1f3",), ("Nf3",), 18)) == "Evaluation unavailable."


def test_san_speech_expands_captures_castling_disambiguation_and_promotion() -> None:
	assert speak_san_move("Nxf7+") == "knight captures f7 check"
	assert speak_san_move("O-O-O") == "queen-side castle"
	assert speak_san_move("Raxd1") == "rook from file a captures d1"
	assert speak_san_move("e8=Q#") == "pawn to e8, promotes to queen checkmate"


def test_san_speech_preserves_castling_check_suffixes_and_zero_notation() -> None:
	assert speak_san_move("O-O+") == "king-side castle check"
	assert speak_san_move("O-O-O#") == "queen-side castle checkmate"
	assert speak_san_move("0-0+") == "king-side castle check"


def test_san_speech_reads_full_square_and_rank_disambiguation() -> None:
	assert speak_san_move("Nb1d2") == "knight from b1 to d2"
	assert speak_san_move("N1d2") == "knight from rank 1 to d2"
	board = BoardState("4k3/8/8/8/8/1N6/8/KN3N2 w - - 0 1")
	assert board.push_uci("b1d2").san == "Nb1d2"


def test_san_speech_keeps_capture_promotion_and_check_details() -> None:
	assert speak_san_move("exd8=Q+") == "pawn from file e captures d8, promotes to queen check"
	assert speak_san_move("d8=N#") == "pawn to d8, promotes to knight checkmate"


def test_engine_errors_are_translated_to_short_user_messages() -> None:
	assert format_engine_error("engine_error") == "The chess engine stopped unexpectedly. Check its configuration."
	assert format_engine_error("invalid_configuration") == "Check the engine path and analysis settings."
	assert format_engine_error("unknown_internal_error") == (
		"Engine analysis failed. Check the engine configuration and try again."
	)
