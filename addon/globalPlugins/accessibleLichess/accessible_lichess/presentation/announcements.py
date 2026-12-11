from dataclasses import dataclass, replace

import chess

from ..chess_core.board import BoardState, MoveRecord, SquareInfo
from .move_speech import Verbosity, describe_move, format_history_move

__all__ = [
	"ClockWarningTracker",
	"PositionAnnouncement",
	"Verbosity",
	"format_clock_announcement",
	"format_coordinate_move",
	"format_game_status",
	"format_history_move",
	"format_move",
	"format_move_announcement",
	"format_online_move_catch_up",
	"format_online_result",
	"format_pgn_boundary",
	"format_position",
	"format_square",
	"plan_opponent_move_announcements",
	"position_announcement",
	"square_accessible_name",
	"summary_announcement",
]


@dataclass(frozen=True)
class OnlineMoveAnnouncement:
	"""One validated opponent move and its stable occurrence identity."""

	text: str
	event_id: str


def plan_opponent_move_announcements(
	*,
	game_id: str,
	previous_fen: str,
	previous_moves: tuple[str, ...],
	current_moves: tuple[str, ...],
	player_color: str,
	verbosity: Verbosity = Verbosity.STANDARD,
) -> tuple[OnlineMoveAnnouncement, ...]:
	"""Describe appended opponent moves from a validated history segment."""
	if not game_id or player_color not in ("white", "black"):
		raise ValueError("Online move announcements require a game and player color")
	if current_moves[: len(previous_moves)] != previous_moves:
		return ()
	board = BoardState(previous_fen)
	planned: list[OnlineMoveAnnouncement] = []
	for offset, uci in enumerate(current_moves[len(previous_moves) :], start=1):
		record = board.push_uci(uci)
		ply = len(previous_moves) + offset
		if record.color != player_color:
			planned.append(
				OnlineMoveAnnouncement(
					text=describe_move(record, verbosity),
					event_id=f"online-move:{game_id}:ply:{ply}:{uci}",
				)
			)
	return tuple(planned)


def format_online_move_catch_up(opponent_move_count: int) -> str:
	"""Summarize a reconnect batch without replaying every missed move."""
	if opponent_move_count < 2:
		raise ValueError("A catch-up summary requires at least two opponent moves")
	return f"Your opponent made {opponent_move_count} moves while the game was catching up."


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
	text = f"{info.coordinate.upper()}, {info.piece or 'empty'}."
	if verbosity is Verbosity.MINIMAL:
		return text
	text += f" {announcement.side_to_move.capitalize()} to move."
	if announcement.last_move is not None:
		text += f" Last move: {describe_move(announcement.last_move, verbosity)}."
	if announcement.is_checkmate:
		text += f" {announcement.side_to_move.capitalize()} is checkmated. End of game."
	elif announcement.is_check:
		text += f" {announcement.side_to_move.capitalize()} king in check."
	if verbosity is Verbosity.DETAILED and announcement.game_over_reason and not announcement.is_checkmate:
		text += f" End of game: {announcement.game_over_reason}."
	return text


def format_square(board: BoardState, coordinate: str) -> str:
	"""Format the concise coordinate and piece announcement used during board navigation."""
	return f"{square_accessible_name(board, coordinate)}."


def square_accessible_name(board: BoardState, coordinate: str, *, is_move_origin: bool = False) -> str:
	"""The one spoken and accessible form of a square: coordinate, then occupant."""
	info = board.describe_square(coordinate)
	piece = info.piece or "empty"
	name = f"{coordinate.upper()}, {piece}"
	return f"{name}, move origin" if is_move_origin else name


def summary_announcement(
	board: BoardState, verbosity: Verbosity = Verbosity.INTERMEDIATE,
) -> str:
	text = f"{board.side_to_move.capitalize()} to move."
	if board.last_move is not None:
		text += f" Last move: {describe_move(board.last_move, verbosity)}."
	if board.is_checkmate:
		text += f" {board.side_to_move.capitalize()} is checkmated. End of game."
	elif board.is_check:
		text += f" {board.side_to_move.capitalize()} king in check."
	elif board.game_over_reason:
		text += f" End of game: {board.game_over_reason}."
	return text


def format_legal_move_list(
	board: BoardState, square: str, *, captures_only: bool, verbosity: Verbosity,
) -> str:
	"""Describe legal moves on the displayed position without changing it."""
	names = [
		describe_move(move, verbosity)
		for move in board.legal_moves(square)
		if not captures_only or move.capture
	]
	if not names:
		return "No legal captures." if captures_only else f"No legal moves from {square}."
	label = "Legal captures" if captures_only else "Legal moves"
	return f"{label} from {square}: {', '.join(names)}."


def format_pgn_boundary(*, forward: bool, has_pgn: bool) -> str:
	if not has_pgn:
		return "No PGN move to review."
	return "End of game." if forward else "Beginning of game."


def format_move_announcement(
	move: MoveRecord,
	board: BoardState,
	*,
	action: str = "played",
	verbosity: Verbosity = Verbosity.STANDARD,
) -> str:
	if action not in ("played", "undone"):
		raise ValueError("Action must be 'played' or 'undone'")
	described = replace(move, check=move.check and not move.checkmate, checkmate=False) if move.checkmate else move
	description = describe_move(described, verbosity)
	if action == "undone":
		return f"Undid: {description}."
	text = f"{description}."
	if board.is_checkmate:
		text += f" Checkmate. {board.side_to_move.capitalize()} loses. End of game."
	elif board.game_over_reason:
		text += f" End of game: {board.game_over_reason}."
	return text


def format_move(move: MoveRecord, verbosity: Verbosity = Verbosity.STANDARD) -> str:
	return describe_move(move, verbosity)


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
	total = max(int(seconds), 0)
	hours, rem = divmod(total, 3600)
	minutes, remaining_seconds = divmod(rem, 60)
	parts: list[str] = []
	if hours:
		parts.append(f"{hours} hour" if hours == 1 else f"{hours} hours")
	if minutes:
		parts.append(f"{minutes} minute" if minutes == 1 else f"{minutes} minutes")
	if remaining_seconds or (not hours and not minutes):
		parts.append(f"{remaining_seconds} second" if remaining_seconds == 1 else f"{remaining_seconds} seconds")
	return f"{side.capitalize()} has {' and '.join(parts)} remaining."


class ClockWarningTracker:
	"""Emit one low-time warning for each side, reporting the real remaining time."""

	def __init__(self, thresholds: tuple[int, ...] = (60, 30, 10)):
		if any(not isinstance(value, int) or value <= 0 for value in thresholds):
			raise ValueError("Clock warning thresholds must be positive whole seconds")
		self._thresholds = tuple(sorted(set(thresholds), reverse=True))
		self._warned = {"white": set(), "black": set()}

	def warning(self, side: str, seconds: float) -> str | None:
		if side not in ("white", "black"):
			raise ValueError("Side must be white or black")
		due = [threshold for threshold in self._thresholds if seconds <= threshold and threshold not in self._warned[side]]
		if not due:
			return None
		self._warned[side].update(due)
		return format_clock_announcement(side, seconds)

	def reset(self) -> None:
		self._warned = {"white": set(), "black": set()}
