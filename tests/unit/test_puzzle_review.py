from io import StringIO

import chess
import chess.pgn
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.models import Puzzle, PuzzleSource
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.review import build_puzzle_review_pgn


def test_puzzle_review_has_solver_position_solution_and_failed_attempt() -> None:
	puzzle = Puzzle(
		id="review-1",
		game_id=None,
		fen=chess.STARTING_FEN,
		solution=("e2e4", "e7e5", "d2d4"),
		rating=1600,
		themes=("fork",),
		mode=PuzzleSource.TRAINING,
	)
	wrong_position = chess.Board(chess.STARTING_FEN).fen()
	text = build_puzzle_review_pgn(puzzle, ((wrong_position, "d2d4"),))
	review = PGNReview.from_text(text)
	game = chess.pgn.read_game(StringIO(text))
	assert game is not None

	assert review.headers["PuzzleId"] == "review-1"
	assert review.headers["PuzzleRating"] == "1600"
	assert review.headers["PuzzleThemes"] == "fork"
	assert review.board_at(0).fen() == chess.STARTING_FEN
	assert [move.uci() for move in game.mainline_moves()] == ["e2e4", "e7e5", "d2d4"]
	assert [variation.move.uci() for variation in game.variations] == ["e2e4", "d2d4"]
	assert game.variations[1].comment == "Attempted move"


def test_puzzle_review_rejects_illegal_solution() -> None:
	puzzle = Puzzle("bad", None, chess.STARTING_FEN, ("e2e5",))

	try:
		build_puzzle_review_pgn(puzzle)
	except ValueError as error:
		assert "illegal" in str(error)
	else:
		raise AssertionError("illegal solution was accepted")
