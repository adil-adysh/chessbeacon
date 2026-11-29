from dataclasses import dataclass
from enum import Enum

import chess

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


def format_history_move(move_number: int, move: MoveRecord) -> str:
	"""Name a reviewed move by move number, color, and SAN."""
	return f"{move_number}, {move.color}, {move.san}."


def format_move(move: MoveRecord, verbosity: Verbosity = Verbosity.STANDARD) -> str:
	if verbosity is Verbosity.MINIMAL:
		return move.san
	if move.capture:
		return f"{move.color.capitalize()} captures on {move.to_square}: {move.san}."
	return f"{move.san}, {move.color} move."


def format_game_status(*, side_to_move: str, status: str, result: str | None = None) -> str:
	if side_to_move not in ("white", "black"):
		raise ValueError("Side to move must be white or black")
	status_text = "".join(f" {letter.lower()}" if letter.isupper() else letter for letter in status).replace("_", " ")
	text = (
		f"{side_to_move.capitalize()} to move. Analysis board."
		if status_text.strip().lower() == "analysis board"
		else f"{side_to_move.capitalize()} to move. Game status: {status_text.strip().lower()}."
	)
	if result:
		text += f" Result: {result}."
	return text


def format_online_result(status: str, winner: str | None) -> str:
	"""Present a terminal Lichess status without exposing API status identifiers."""
	if winner not in (None, "white", "black"):
		winner = None
	if status == "mate":
		return f"Checkmate. {winner.capitalize()} wins." if winner else "Checkmate."
	if status == "resign":
		return f"{winner.capitalize()} wins by resignation." if winner else "Game ended by resignation."
	if status in {"outoftime", "timeout"}:
		return f"{winner.capitalize()} wins on time." if winner else "Game drawn on time."
	if status == "stalemate":
		return "Game drawn by stalemate."
	if status in {"draw", "variantEnd"} and winner is None:
		return "Game drawn."
	if status == "aborted" or status == "noStart":
		return "Game aborted."
	if status == "cheat":
		return f"{winner.capitalize()} wins by forfeit." if winner else "Game ended by forfeit."
	if status == "unknownFinish":
		return f"{winner.capitalize()} wins. Game ended." if winner else "Game ended."
	return f"{winner.capitalize()} wins. Game ended." if winner else "Game ended."


def format_coordinate_move(uci: str) -> str:
	"""Provide a readable square fallback when full move history is unavailable."""
	try:
		move = chess.Move.from_uci(uci)
	except ValueError:
		return "Last move details are unavailable."
	text = f"{chess.square_name(move.from_square)} to {chess.square_name(move.to_square)}"
	if move.promotion:
		text += f", promotes to {chess.piece_name(move.promotion)}"
	return f"Last move: {text}."


def format_clock_announcement(side: str, seconds: float) -> str:
	if side not in ("white", "black"):
		raise ValueError("Side must be white or black")
	seconds = max(seconds, 0)
	minutes = int(seconds // 60)
	remaining_seconds = int(seconds % 60)
	minute_word = "minute" if minutes == 1 else "minutes"
	second_word = "second" if remaining_seconds == 1 else "seconds"
	return f"{side.capitalize()} has {minutes} {minute_word} {remaining_seconds} {second_word} remaining."


class ClockWarningTracker:
	"""Emit each configured low-time warning once for each side in one game."""

	def __init__(self, thresholds: tuple[int, ...] = (60, 30, 10)):
		if any(not isinstance(value, int) or value <= 0 for value in thresholds):
			raise ValueError("Clock warning thresholds must be positive whole seconds")
		self._thresholds = tuple(sorted(set(thresholds), reverse=True))
		self._warned = {"white": set(), "black": set()}

	def warning(self, side: str, seconds: float) -> str | None:
		if side not in ("white", "black"):
			raise ValueError("Side must be white or black")
		for threshold in self._thresholds:
			if seconds <= threshold and threshold not in self._warned[side]:
				self._warned[side].add(threshold)
				return f"{side.capitalize()} has {threshold} seconds remaining."
		return None

	def reset(self) -> None:
		self._warned = {"white": set(), "black": set()}
