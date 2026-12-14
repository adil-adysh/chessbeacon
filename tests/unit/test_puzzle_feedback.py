import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.presentation.move_speech import Verbosity
from globalPlugins.accessibleLichess.accessible_lichess.presentation.puzzle_feedback import (
	describe_puzzle_completion,
	describe_puzzle_outcome,
	describe_puzzle_previous_move,
	first_solver_square,
	puzzle_hint_messages,
	puzzle_links,
)
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.models import (
	Puzzle,
	PuzzleAttempt,
	PuzzleTrainingMode,
)


def test_initial_focus_square_belongs_to_side_to_move() -> None:
	board = chess.Board("4k3/8/8/8/8/8/8/4K3 b - - 0 1")

	assert first_solver_square(board) == "e8"


def test_initial_focus_prefers_a_piece_with_a_legal_move() -> None:
	assert first_solver_square(chess.Board()) == "b1"


def test_initial_focus_falls_back_for_empty_position() -> None:
	board = chess.Board(None)

	assert first_solver_square(board) == "e4"


def test_preceding_puzzle_move_uses_shared_move_wording() -> None:
	puzzle = Puzzle(
		"p1",
		"g1",
		"rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq e6 0 2",
		("g1f3",),
		initial_ply=1,
		last_move="e7e5",
		game_pgn="1. e4 e5",
	)

	assert describe_puzzle_previous_move(puzzle, Verbosity.BEGINNER) == "Black pawn from e7 to e5"


def test_preceding_puzzle_move_uses_zero_based_initial_ply_including_black_move() -> None:
	puzzle = Puzzle(
		"p1",
		"g1",
		"r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3",
		("d2d4",),
		initial_ply=3,
		last_move="b8c6",
		game_pgn="1. e4 e5 2. Nf3 Nc6",
	)

	assert describe_puzzle_previous_move(puzzle, Verbosity.BEGINNER) == "Black knight from b8 to c6"


def test_preceding_move_uses_game_history_when_api_last_move_is_omitted() -> None:
	puzzle = Puzzle(
		"p1",
		"g1",
		"rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq e6 0 2",
		("g1f3",),
		initial_ply=1,
		game_pgn="1. e4 e5",
	)

	assert describe_puzzle_previous_move(puzzle, Verbosity.BEGINNER) == "Black pawn from e7 to e5"


def test_puzzle_completion_reports_solver_move_count_and_catalogue_themes() -> None:
	puzzle = Puzzle(
		"p1", None, chess.STARTING_FEN, ("e2e4", "e7e5", "g1f3"), themes=("fork", "backRankMate")
	)

	assert describe_puzzle_completion(puzzle, 2) == "Puzzle solved in 2 moves. Themes: Fork, Back rank mate."


def test_puzzle_completion_without_theme_metadata_only_reports_known_move_count() -> None:
	puzzle = Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",))

	assert describe_puzzle_completion(puzzle, 1) == "Puzzle solved in one move."
	with pytest.raises(ValueError, match="positive integer"):
		describe_puzzle_completion(puzzle, 0)


def test_preceding_move_is_unknown_without_game_history() -> None:
	puzzle = Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",), last_move="d7d5")

	assert describe_puzzle_previous_move(puzzle, Verbosity.STANDARD) is None


def test_puzzle_links_quote_ids_and_original_game_is_optional() -> None:
	puzzle = Puzzle("local:p/1", "g/1", chess.STARTING_FEN, ("e2e4",))

	assert puzzle_links(puzzle) == (
		"https://lichess.org/training/p%2F1",
		"https://lichess.org/g%2F1",
	)
	assert puzzle_links(Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",))) == (
		"https://lichess.org/training/p1",
		None,
	)


def test_puzzle_hints_skip_missing_theme_and_describe_moves_without_raw_uci() -> None:
	puzzle = Puzzle("p1", None, chess.STARTING_FEN, ("g1f3",))
	hints = puzzle_hint_messages(puzzle, chess.Board(), 0, Verbosity.BEGINNER)

	assert hints[:3] == (
		"Consider moving a knight.",
		"Look at the knight on g1.",
		"Consider f3.",
	)
	assert "g1f3" not in hints[-1]
	assert "knight" in hints[-1]


def test_puzzle_hint_announces_only_one_available_tactical_idea() -> None:
	puzzle = Puzzle("p1", None, chess.STARTING_FEN, ("g1f3",), themes=("middlegame", "fork", "pin"))
	hints = puzzle_hint_messages(puzzle, chess.Board(), 0, Verbosity.STANDARD)

	assert hints[0] == "Look for a fork."
	assert len(hints) == 5
	assert all("pin" not in hint and "middlegame" not in hint for hint in hints)


@pytest.mark.parametrize(
	("attempt", "expected"),
	[
		(PuzzleAttempt("p1", PuzzleTrainingMode.INDEPENDENT), "Puzzle solved."),
		(PuzzleAttempt("p1", PuzzleTrainingMode.INDEPENDENT, failed=True), "Completed after a mistake."),
		(PuzzleAttempt("p1", PuzzleTrainingMode.PRACTICE, assisted=True), "Completed with assistance."),
		(PuzzleAttempt("p1", PuzzleTrainingMode.PRACTICE), "Practice puzzle solved."),
		(PuzzleAttempt("p1", PuzzleTrainingMode.PRACTICE, failed=True), "Practice puzzle completed after a mistake."),
	],
)
def test_puzzle_outcome_speech_distinguishes_independent_mistake_assistance_and_practice(
	attempt: PuzzleAttempt, expected: str
) -> None:
	assert describe_puzzle_outcome(attempt) == expected
	assert describe_puzzle_completion(Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",)), 1, attempt).startswith(expected[:-1])


def test_preceding_move_uses_last_uci_when_game_history_is_missing() -> None:
	puzzle = Puzzle(
		"p1",
		None,
		"rnbqkb1r/pppppppp/5n2/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 1 2",
		("d2d4",),
		last_move="g8f6",
	)

	assert describe_puzzle_previous_move(puzzle, Verbosity.BEGINNER) == "Black knight moved from g8 to f6"


def test_preceding_move_fallback_does_not_claim_unknown_capture_status() -> None:
	puzzle = Puzzle(
		"p1",
		None,
		"4k3/8/8/8/4p3/8/8/4K3 w - - 0 3",
		("e1d1",),
		last_move="d5e4",
	)

	assert describe_puzzle_previous_move(puzzle, Verbosity.STANDARD) == "Black pawn moved from d5 to e4"
