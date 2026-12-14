from __future__ import annotations

import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.models import (
	Puzzle,
	PuzzleSource,
	PuzzleTrainingMode,
)
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.reconstruction import (
	InvalidPuzzle,
	puzzle_from_payload,
)
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.session import PuzzleSession, PuzzleState


def _payload(fen: str, moves: list[str]) -> dict:
	return {"game": {"id": "game1"}, "puzzle": {"id": "p1", "fen": fen, "solution": moves,
		"rating": 1500, "plays": 12, "themes": ["fork"]}}


def test_reconstructs_and_validates_solution_with_special_moves() -> None:
	fen = "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"
	puzzle = puzzle_from_payload(_payload(fen, ["e1g1"]))
	assert puzzle.fen == fen
	assert puzzle.themes == ("fork",)
	assert puzzle.rating == 1500


@pytest.mark.parametrize(
	("fen", "move"),
	[
		("7k/P7/8/8/8/8/8/7K w - - 0 1", "a7a8n"),
		("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2", "e5d6"),
	],
)
def test_reconstructs_underpromotion_and_en_passant(fen: str, move: str) -> None:
	assert puzzle_from_payload(_payload(fen, [move])).solution == (move,)


def test_rejects_illegal_solution_before_attempt_creation() -> None:
	with pytest.raises(InvalidPuzzle):
		puzzle_from_payload(_payload(chess.STARTING_FEN, ["e2e5"]))


def test_session_applies_opponent_response_and_solves_once() -> None:
	puzzle = Puzzle("p1", None, chess.STARTING_FEN, ("e2e4", "e7e5", "g1f3"))
	session = PuzzleSession(puzzle)
	assert session.play("e2e4") == ("e7e5",)
	assert session.board.turn == chess.WHITE
	assert session.play("g1f3") == ()
	assert session.state is PuzzleState.SOLVED
	assert session.attempt.completed
	with pytest.raises(RuntimeError):
		session.play("f2e2")


def test_wrong_legal_move_marks_failure_but_illegal_move_does_not() -> None:
	puzzle = Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",))
	session = PuzzleSession(puzzle)
	with pytest.raises(ValueError, match="Illegal"):
		session.play("e2e5")
	assert not session.attempt.failed
	assert session.play("d2d4") == ()
	assert session.attempt.failed
	assert session.position_fen == chess.STARTING_FEN
	assert session.incorrect_moves == ((chess.STARTING_FEN, "d2d4"),)


def test_assistance_transitions_to_practice_and_reveal_is_nonrated() -> None:
	puzzle = Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",))
	session = PuzzleSession(puzzle)
	assert session.reveal_solution() == ("e2e4",)
	assert session.attempt.assisted
	assert session.attempt.mode is PuzzleTrainingMode.PRACTICE
	assert session.attempt.submission_state == "notSubmitted"
	assert session.original_attempt is not None
	assert session.original_attempt.mode is PuzzleTrainingMode.INDEPENDENT
	assert not session.original_attempt.assisted
	assert session.solution_review_cursor == 0


def test_assisting_after_a_pending_independent_result_keeps_status_on_original_only() -> None:
	session = PuzzleSession(Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",)))
	session.play("d2d4")
	session.set_submission_state("pending")
	session.mark_assisted()

	assert session.attempt.assisted
	assert session.attempt.submission_state == "notSubmitted"
	assert session.original_attempt is not None
	assert session.original_attempt.failed
	assert session.original_attempt.submission_state == "pending"
	session.set_submission_state("confirmed")
	assert session.attempt.submission_state == "notSubmitted"
	assert session.original_attempt.submission_state == "confirmed"


def test_revealed_solution_supports_forward_backward_home_and_end_review() -> None:
	puzzle = Puzzle("p1", None, chess.STARTING_FEN, ("e2e4", "e7e5", "g1f3"))
	session = PuzzleSession(puzzle)
	session.play("e2e4")

	assert session.reveal_solution() == puzzle.solution
	assert session.position_fen == chess.STARTING_FEN
	assert session.move_solution_review(1) == "e2e4"
	assert session.solution_review_cursor == 1
	assert session.move_solution_review(1) == "e7e5"
	assert session.move_solution_review(-1) == "e7e5"
	assert session.solution_review_cursor == 1
	session.jump_solution_review(end=True)
	assert session.solution_review_cursor == len(puzzle.solution)
	assert session.move_solution_review(1) is None
	session.jump_solution_review(end=False)
	assert session.solution_review_cursor == 0
	assert session.position_fen == chess.STARTING_FEN
	assert session.move_solution_review(-1) is None


def test_retry_restarts_as_practice_and_preserves_failed_move_for_review() -> None:
	puzzle = Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",))
	session = PuzzleSession(puzzle)
	session.play("d2d4")
	session.submission_state = "confirmed"
	session.retry_as_practice()
	assert session.mode is PuzzleTrainingMode.PRACTICE
	assert session.state is PuzzleState.SOLVING
	assert session.position_fen == chess.STARTING_FEN
	assert session.incorrect_moves == ((chess.STARTING_FEN, "d2d4"),)
	assert not session.attempt.failed
	assert not session.attempt.assisted
	assert not session.attempt.completed
	assert session.attempt.submission_state == "notSubmitted"
	assert session.original_attempt is not None
	assert session.original_attempt.failed
	assert session.original_attempt.mode is PuzzleTrainingMode.INDEPENDENT
	assert session.original_attempt.submission_state == "confirmed"
	session.play("e2e4")
	assert session.attempt.completed
	assert not session.attempt.failed
	assert session.original_attempt is not None and session.original_attempt.failed
	session.set_submission_state("outcomeUnknown")
	assert session.attempt.submission_state == "notSubmitted"
	assert session.original_attempt.submission_state == "outcomeUnknown"


def test_pgn_reconstruction_uses_initial_ply_when_fen_omitted() -> None:
	payload = {
		"game": {"id": "g", "pgn": "1. e4 e5 2. Nf3 Nc6"},
		"puzzle": {"id": "p", "initialPly": 3, "solution": ["d2d4"], "themes": []},
	}
	puzzle = puzzle_from_payload(payload)
	board = chess.Board(puzzle.fen)
	assert board.turn == chess.WHITE
	assert board.piece_at(chess.E5) == chess.Piece(chess.PAWN, chess.BLACK)
	assert board.piece_at(chess.C6) == chess.Piece(chess.KNIGHT, chess.BLACK)
	assert puzzle.mode is PuzzleSource.TRAINING
