from dataclasses import dataclass
from enum import Enum

from ..chess_core.board import BoardState, MoveRecord, SquareInfo


class Verbosity(str, Enum):
	MINIMAL = "minimal"
	STANDARD = "standard"
	DETAILED = "detailed"


@dataclass(frozen=True)
class PositionAnnouncement:
	square: SquareInfo
	side_to_move: str
	last_move: MoveRecord | None
	is_check: bool
	is_checkmate: bool
	game_over_reason: str | None


def position_announcement(board: BoardState, coordinate: str) -> PositionAnnouncement:
	return PositionAnnouncement(
		square=board.describe_square(coordinate),
		side_to_move=board.side_to_move,
		last_move=board.last_move,
		is_check=board.is_check,
		is_checkmate=board.is_checkmate,
		game_over_reason=board.game_over_reason,
	)


def format_position(announcement: PositionAnnouncement, verbosity: Verbosity = Verbosity.STANDARD) -> str:
	info = announcement.square
	if info.piece is None:
		text = f"No piece on {info.coordinate}."
	else:
		text = f"{info.coordinate}, {info.piece}."
	if verbosity is Verbosity.MINIMAL:
		return text
	text += f" {announcement.side_to_move.capitalize()} to move."
	if announcement.last_move is not None:
		text += f" Last move: {announcement.last_move.san}."
	if announcement.is_checkmate:
		text += f" {announcement.side_to_move.capitalize()} is checkmated. End of game."
	elif announcement.is_check:
		text += f" {announcement.side_to_move.capitalize()} king in check."
	if verbosity is Verbosity.DETAILED and announcement.game_over_reason and not announcement.is_checkmate:
		text += f" End of game: {announcement.game_over_reason}."
	return text


def format_square(board: BoardState, coordinate: str) -> str:
	"""Format the concise coordinate and piece announcement used during board navigation."""
	return format_position(position_announcement(board, coordinate), Verbosity.MINIMAL)


def square_accessible_name(board: BoardState, coordinate: str, *, is_move_origin: bool = False) -> str:
	info = board.describe_square(coordinate)
	piece = info.piece or "empty"
	name = f"{coordinate.upper()}, {piece}"
	return f"{name}, move origin" if is_move_origin else name


def summary_announcement(board: BoardState) -> str:
	text = f"{board.side_to_move.capitalize()} to move."
	if board.last_move is not None:
		text += f" Last move: {board.last_move.san}."
	if board.is_checkmate:
		text += f" {board.side_to_move.capitalize()} is checkmated. End of game."
	elif board.is_check:
		text += f" {board.side_to_move.capitalize()} king in check."
	elif board.game_over_reason:
		text += f" End of game: {board.game_over_reason}."
	return text


def format_pgn_boundary(*, forward: bool, has_pgn: bool) -> str:
	if not has_pgn:
		return "No PGN move to review."
	return "End of game." if forward else "Beginning of game."


def format_move_announcement(move: MoveRecord, board: BoardState, *, action: str = "played") -> str:
	if action not in ("played", "undone"):
		raise ValueError("Action must be 'played' or 'undone'")
	if action == "undone" and move.capture:
		move_text = f"white capture of the {move.captured_piece} on {move.to_square}" if move.color == "white" else f"black capture of the {move.captured_piece} on {move.to_square}"
	elif action == "undone":
		move_text = f"{move.color} {move.moving_piece.removeprefix(move.color + ' ')} move from {move.to_square} to {move.from_square}"
	elif move.capture:
		move_text = f"{move.color.capitalize()} captures the {move.captured_piece} on {move.to_square}"
	else:
		piece = move.moving_piece.removeprefix(move.color + " ")
		move_text = f"{move.color.capitalize()} {piece} moves from {move.from_square} to {move.to_square}"
	if len(move.uci) == 5:
		promotion = {"q": "queen", "r": "rook", "b": "bishop", "n": "knight"}[move.uci[-1]]
		move_text += f", promotes to {promotion}"
	text = f"Undid {move_text}: {move.san}." if action == "undone" else f"{move_text}: {move.san}."
	if board.is_checkmate:
		text += f" Checkmate. {board.side_to_move.capitalize()} loses. End of game."
	elif board.is_check:
		text += f" {board.side_to_move.capitalize()} king in check."
	elif board.game_over_reason:
		text += f" End of game: {board.game_over_reason}."
	return text


def format_move(move: MoveRecord, verbosity: Verbosity = Verbosity.STANDARD) -> str:
	if verbosity is Verbosity.MINIMAL:
		return move.san
	if move.capture:
		return f"{move.color.capitalize()} captures on {move.to_square}: {move.san}."
	return f"{move.san}, {move.color} move."
