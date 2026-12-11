"""Identify a confirmed online move by its submission identity, never by matching text."""

from __future__ import annotations

import chess

from ..chess_core.board import MoveRecord
from ..chess_core.move_line import describe_uci_line
from .move_speech import Verbosity, describe_move


def confirmed_move_record(
	*,
	initial_fen: str | None,
	moves,
	base_moves,
	pending_uci: str,
) -> MoveRecord | None:
	"""Return the exact submitted move, located by its own historical index.

	The same UCI text can appear earlier in a game with a different meaning, so the
	index is the length of the history the move was submitted against and both the
	prefix and the move at that index must still agree.
	"""
	history = tuple(moves)
	base = tuple(base_moves)
	index = len(base)
	if index >= len(history) or history[:index] != base or history[index] != pending_uci:
		return None
	try:
		records = describe_uci_line(initial_fen or chess.STARTING_FEN, history[: index + 1])
	except ValueError:
		return None
	return records[-1] if records else None


def describe_confirmation(record: MoveRecord, verbosity: Verbosity = Verbosity.STANDARD) -> str:
	"""Name the move that was accepted, with its own number and color."""
	if not isinstance(record, MoveRecord):
		raise TypeError("A move record is required")
	return f"Move {record.move_number}, {describe_move(record, verbosity)}: confirmed."
