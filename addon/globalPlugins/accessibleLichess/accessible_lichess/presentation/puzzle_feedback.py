"""Small accessibility helpers for puzzle solving feedback."""

from __future__ import annotations

from io import StringIO
from urllib.parse import quote

import chess
import chess.pgn

from ..chess_core.move_line import describe_uci_line
from ..puzzles.models import Puzzle, PuzzleAttempt, PuzzleTrainingMode
from ..puzzles.theme_catalog import THEMES
from .move_speech import Verbosity, describe_move, describe_move_facts


def first_solver_square(board: chess.Board) -> str:
	"""Return a square containing a piece the solver can move first."""
	for square in chess.SQUARES:
		piece = board.piece_at(square)
		if (
			piece is not None
			and piece.color == board.turn
			and any(move.from_square == square for move in board.legal_moves)
		):
			return chess.square_name(square)
	return "e4"


def describe_puzzle_completion(
	puzzle: Puzzle,
	solver_moves: int,
	attempt: PuzzleAttempt | None = None,
) -> str:
	"""Describe completed-puzzle facts without leaking them before completion."""
	if not isinstance(solver_moves, int) or isinstance(solver_moves, bool) or solver_moves < 1:
		raise ValueError("Solver move count must be a positive integer")
	status = describe_puzzle_outcome(attempt).removesuffix(".") if attempt is not None else "Puzzle solved"
	if solver_moves == 1:
		message = f"{status} in one move."
	else:
		message = f"{status} in {solver_moves} moves."
	labels = {item["slug"]: item["label"] for item in THEMES}
	themes = tuple(
		labels.get(theme, theme)
		for theme in puzzle.themes
		if theme != "mix"
	)
	if themes:
		message += " Themes: " + ", ".join(themes) + "."
	return message


_HINT_IDEAS = {
	"attraction": "Look for a decoy or attraction.",
	"deflection": "Look for a way to deflect a defender.",
	"discoveredAttack": "Look for a discovered attack.",
	"discoveredCheck": "Look for a discovered check.",
	"fork": "Look for a fork.",
	"interference": "Look for an interference move.",
	"pin": "Look for a pin.",
	"sacrifice": "Look for a useful sacrifice.",
	"skewer": "Look for a skewer.",
	"mateIn1": "Look for a forced checkmate in one.",
	"mateIn2": "Look for a forced checkmate in two.",
}


def puzzle_hint_messages(
	puzzle: Puzzle,
	board: chess.Board,
	solution_index: int,
	verbosity: Verbosity,
	*,
	include_theme: bool = True,
) -> tuple[str, ...]:
	"""Build distinct, progressively specific hints for the current solver position."""
	if solution_index < 0 or solution_index >= len(puzzle.solution):
		return ()
	move = chess.Move.from_uci(puzzle.solution[solution_index])
	piece = board.piece_at(move.from_square)
	if piece is None or piece.color != board.turn:
		return ()
	hints: list[str] = []
	if include_theme:
		idea = next((_HINT_IDEAS[slug] for slug in puzzle.themes if slug in _HINT_IDEAS), None)
		if idea:
			hints.append(idea)
	piece_name = chess.piece_name(piece.piece_type)
	from_square = chess.square_name(move.from_square)
	to_square = chess.square_name(move.to_square)
	hints.extend((
		f"Consider moving a {piece_name}.",
		f"Look at the {piece_name} on {from_square}.",
		f"Consider {to_square}.",
		describe_move(describe_uci_line(board.fen(), (move.uci(),))[0], verbosity),
	))
	return tuple(hints)


def describe_puzzle_outcome(attempt: PuzzleAttempt) -> str:
	"""Name the result without implying independent success after a mistake or hint."""
	if attempt.assisted:
		return "Completed with assistance."
	if attempt.mode is PuzzleTrainingMode.PRACTICE:
		return "Practice puzzle completed after a mistake." if attempt.failed else "Practice puzzle solved."
	if attempt.failed:
		return "Completed after a mistake."
	return "Puzzle solved."


def puzzle_links(puzzle: Puzzle) -> tuple[str, str | None]:
	"""Return safe official Lichess links for this puzzle and its source game."""
	puzzle_id = puzzle.id.removeprefix("local:")
	training_url = f"https://lichess.org/training/{quote(puzzle_id, safe='')}"
	game_url = f"https://lichess.org/{quote(puzzle.game_id, safe='')}" if puzzle.game_id else None
	return training_url, game_url


def describe_puzzle_previous_move(puzzle: Puzzle, verbosity: Verbosity) -> str | None:
	"""Describe the opponent's preceding move with ChessBeacon's shared move wording."""
	if puzzle.game_pgn is not None and puzzle.initial_ply is not None and puzzle.initial_ply >= 0:
		game = chess.pgn.read_game(StringIO(puzzle.game_pgn))
		if game is not None and not game.errors:
			moves = tuple(game.mainline_moves())
			if len(moves) > puzzle.initial_ply:
				try:
					records = describe_uci_line(
						game.board().fen(), (move.uci() for move in moves[: puzzle.initial_ply + 1])
					)
				except (ValueError, AssertionError):
					pass
				else:
					return describe_move(records[-1], verbosity)
	if puzzle.last_move is None:
		return None
	try:
		move = chess.Move.from_uci(puzzle.last_move)
		board = chess.Board(puzzle.fen)
		piece = board.piece_at(move.to_square)
		if not board.is_valid() or piece is None:
			return None
		piece_type = chess.PAWN if move.promotion else piece.piece_type
		castling = None
		if piece_type == chess.KING and abs(chess.square_file(move.to_square) - chess.square_file(move.from_square)) == 2:
			castling = "kingside" if chess.square_file(move.to_square) > chess.square_file(move.from_square) else "queenside"
		return describe_move_facts(
			color=chess.COLOR_NAMES[not board.turn],
			piece=chess.piece_name(piece_type),
			from_square=chess.square_name(move.from_square),
			to_square=chess.square_name(move.to_square),
			capture=None,
			captured_piece=None,
			castling=castling,
			promotion=chess.piece_name(move.promotion) if move.promotion else None,
			check=board.is_check(),
			verbosity=verbosity,
		)
	except (ValueError, AssertionError):
		return None
