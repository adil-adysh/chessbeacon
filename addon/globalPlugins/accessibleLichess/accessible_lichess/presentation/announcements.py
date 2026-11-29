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


def format_move(move: MoveRecord, verbosity: Verbosity = Verbosity.STANDARD) -> str:
	if verbosity is Verbosity.MINIMAL:
		return move.san
	if move.capture:
		return f"{move.color.capitalize()} captures on {move.to_square}: {move.san}."
	return f"{move.san}, {move.color} move."
