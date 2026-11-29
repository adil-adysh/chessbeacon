from globalPlugins.accessibleLichess.accessible_lichess.engine.models import Variation
from globalPlugins.accessibleLichess.accessible_lichess.engine.presentation import (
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


def test_mate_is_announced_explicitly_without_converting_to_pawns() -> None:
	variation = Variation(1, None, 3, ("g1f3",), ("Nf3",), 12)
	assert format_variation(variation) == "First choice: knight to f3. mate in 3 for White."


def test_san_speech_expands_captures_castling_disambiguation_and_promotion() -> None:
	assert speak_san_move("Nxf7+") == "knight captures f7 check"
	assert speak_san_move("O-O-O") == "queen-side castle"
	assert speak_san_move("Raxd1") == "rook from file a captures d1"
	assert speak_san_move("e8=Q#") == "pawn to e8, promotes to queen checkmate"
