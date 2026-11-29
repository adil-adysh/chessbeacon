import globalPlugins.accessibleLichess  # noqa: F401 - adds the bundled chess package to sys.path
import pytest

from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview


def test_review_seek_visits_initial_middle_and_final_positions():
	review = PGNReview.from_text("[Result \"*\"]\n\n1. e4 e5 2. Nf3 *")
	initial_fen = review.fen

	review.seek(2)
	middle_fen = review.fen
	assert review.index == 2
	assert review.board.describe_square("e5").piece == "black pawn"

	review.seek(0)
	assert review.fen == initial_fen
	assert review.index == 0
	review.seek(3)
	assert review.index == 3
	assert review.board.describe_square("f3").piece == "white knight"
	assert middle_fen != review.fen


def test_review_seek_rejects_invalid_ply_without_mutating_cursor():
	review = PGNReview.from_text("[Result \"*\"]\n\n1. e4 e5 *")
	review.seek(1)
	fen = review.fen

	for ply in (-1, 3, True, 1.5):
		with pytest.raises(ValueError):
			review.seek(ply)
		assert review.index == 1
		assert review.fen == fen
