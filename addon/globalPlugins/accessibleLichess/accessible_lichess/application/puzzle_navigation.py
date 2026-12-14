"""The View-mode read-only command subset available on a puzzle board."""

from __future__ import annotations

import chess

from ..chess_core.board import resolve_move_notation
from ..presentation.puzzle_navigation import (
	puzzle_piece_locations,
	puzzle_position_status,
	puzzle_rank_or_file,
)
from .commands import BoardCommand, CommandKind, CommandResult


def resolve_puzzle_move_command(board: chess.Board, notation: str) -> tuple[str, str]:
	"""Resolve typed SAN/UCI to validated UCI plus its destination focus square."""
	move = resolve_move_notation(board, notation)
	return move.uci(), chess.square_name(move.to_square)


def execute_puzzle_navigation_command(
	command: BoardCommand,
	*,
	puzzle_id: str,
	turn_white: bool,
	last_move: str | None,
	board: chess.Board,
	white_at_bottom: bool,
) -> CommandResult:
	"""Run safe inspection/navigation commands without changing puzzle state."""
	kind = command.kind
	if kind is CommandKind.BOARD:
		return CommandResult(True, True, focus_target="board")
	if kind is CommandKind.PIECES and command.argument is not None:
		return CommandResult(True, True, puzzle_piece_locations(board, command.argument, white_at_bottom=white_at_bottom))
	if kind is CommandKind.SCAN and command.argument is not None:
		return CommandResult(True, True, puzzle_rank_or_file(board, command.argument, white_at_bottom=white_at_bottom))
	if kind is CommandKind.ANNOUNCE_LAST_MOVE:
		message = "Last move: " + _uci_words(last_move) + "." if last_move else "No moves have been made."
		return CommandResult(True, True, message)
	if kind is CommandKind.ANNOUNCE_POSITION_STATUS:
		return CommandResult(True, True, puzzle_position_status(board))
	if kind is CommandKind.ANNOUNCE_CONTEXT:
		return CommandResult(True, True, f"Puzzle {puzzle_id}. {'White' if turn_white else 'Black'} to move.")
	if kind is CommandKind.HELP:
		return CommandResult(
			True,
			True,
			"View commands: b or board [square] focuses the board; p K, Q, R, B, N, or P lists pieces; lowercase piece letters list Black, uppercase list White, p A lists all White, and p a lists all Black; s 1 through 8 reads a rank and s a through h reads a file; last, status, context, and readmoves report the current puzzle; SAN/UCI text enters a move; inspection commands include value, threats, mobility, compare, pieces, weakpieces, control, access, files, file, rank, diagonal, whatif, and uncontrolled. Puzzle boards do not support engine, analysis-mode, or source-history commands.",
		)
	return CommandResult(
		False,
		False,
		"That command is unavailable in puzzle solving. Use View board navigation, a SAN/UCI move, a deterministic inspection command, status, context, last, readmoves, or help. Engine commands are unavailable.",
	)


def _uci_words(uci: str) -> str:
	move = chess.Move.from_uci(uci)
	return f"{chess.square_name(move.from_square)} to {chess.square_name(move.to_square)}"
