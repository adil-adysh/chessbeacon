"""Read-only board navigation speech for the puzzle activity."""

from __future__ import annotations

import chess

from ..application.commands import BoardCommand, CommandKind, CommandResult
from ..chess_core.board import BoardState


def puzzle_piece_locations(board: chess.Board, prefix: str, *, white_at_bottom: bool = True) -> str:
	all_pieces = prefix.lower() == "a"
	color = chess.WHITE if prefix.isupper() else chess.BLACK
	piece_type = None if all_pieces else chess.PIECE_SYMBOLS.index(prefix.lower())
	files = "abcdefgh" if white_at_bottom else "hgfedcba"
	ranks = "87654321" if white_at_bottom else "12345678"
	squares = []
	for rank in ranks:
		for file in files:
			name = f"{file}{rank}"
			piece = board.piece_at(chess.parse_square(name))
			if piece is not None and piece.color == color and (
				piece_type is None or piece.piece_type == piece_type
			):
				squares.append(name)
	if all_pieces:
		return f"{'White' if color else 'Black'} all pieces: " + (", ".join(squares) if squares else "none")
	label = f"{prefix} pieces"
	return f"{'White' if color else 'Black'} {label}: " + (", ".join(squares) if squares else "none")


def puzzle_rank_or_file(board: chess.Board, value: str, *, white_at_bottom: bool = True) -> str:
	state = BoardState(board)
	order = state.ordered_squares(white_at_bottom)
	value = value.lower()
	if value.isdigit():
		squares = [name for name in order if name[1] == value]
		label = f"Rank {value}"
	else:
		squares = [name for name in order if name[0] == value]
		label = f"File {value}"
	occupants = [f"{name}, {state.describe_square(name).piece or 'empty'}" for name in squares]
	return f"{label}: " + "; ".join(occupants)


def puzzle_position_status(board: chess.Board) -> str:
	color = "White" if board.turn else "Black"
	if board.is_checkmate():
		return f"{color} is checkmated."
	if board.is_stalemate():
		return "Stalemate."
	if board.is_check():
		return f"{color} to move. Check."
	return f"{color} to move."


def execute_puzzle_navigation_command(
	command: BoardCommand,
	*,
	puzzle_id: str,
	turn_white: bool,
	last_move: str | None,
	board: chess.Board,
	white_at_bottom: bool,
) -> CommandResult:
	"""Format the safe board-navigation commands supported during puzzle solving."""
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


def cycle_puzzle_piece(
	board: chess.Board,
	current_square: str,
	piece_symbol: str,
	*,
	reverse: bool = False,
	white_at_bottom: bool = True,
) -> str | None:
	"""Return the next square containing the requested piece type in board order."""
	files = "abcdefgh" if white_at_bottom else "hgfedcba"
	ranks = "87654321" if white_at_bottom else "12345678"
	piece_type = chess.PIECE_SYMBOLS.index(piece_symbol.lower())
	squares = [
		f"{file}{rank}"
		for rank in ranks
		for file in files
		if (piece := board.piece_at(chess.parse_square(f"{file}{rank}"))) is not None
		and piece.piece_type == piece_type
	]
	if not squares:
		return None
	try:
		index = squares.index(current_square)
	except ValueError:
		return squares[-1] if reverse else squares[0]
	return squares[(index + (-1 if reverse else 1)) % len(squares)]


def adjacent_visual_square(
	current_square: str,
	direction: str,
	*,
	white_at_bottom: bool = True,
) -> str | None:
	"""Resolve an arrow direction in the board's displayed orientation."""
	if direction not in {"left", "right", "up", "down"}:
		raise ValueError("Unknown board direction")
	square = chess.parse_square(current_square)
	file_delta = {"left": -1, "right": 1}.get(direction, 0)
	rank_delta = {"up": 1, "down": -1}.get(direction, 0)
	if not white_at_bottom:
		file_delta *= -1
		rank_delta *= -1
	file_index = chess.square_file(square) + file_delta
	rank_index = chess.square_rank(square) + rank_delta
	if not (0 <= file_index < 8 and 0 <= rank_index < 8):
		return None
	return chess.square_name(chess.square(file_index, rank_index))
