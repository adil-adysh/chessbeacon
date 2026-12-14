"""The one authority for naming a chess move in words.

Every feature describes a move through this module, either from a `MoveRecord`
that carries the full position facts or, where no position exists, from SAN text.
Keeping one wording function means a color, move number, capture, castling or
promotion can never be described differently in two workspaces.
"""

from __future__ import annotations

import re

from ..chess_core.board import MoveRecord
from ..chess_core.move_line import describe_uci_line
from ..speech_levels import Verbosity, verbosity_from_setting

__all__ = [
	"Verbosity",
	"describe_move",
	"describe_san",
	"describe_uci_moves",
	"format_history_move",
	"move_notation",
	"verbosity_from_setting",
]


_PIECE_NAMES = {"K": "king", "Q": "queen", "R": "rook", "B": "bishop", "N": "knight"}
_PROMOTION_NAMES = {"Q": "queen", "R": "rook", "B": "bishop", "N": "knight"}


def _named(color: str) -> str:
	if color not in ("white", "black"):
		raise ValueError("A move color must be white or black")
	return color.capitalize()


def _castling_side(value: str) -> str:
	if value not in ("kingside", "queenside"):
		raise ValueError("Castling must be kingside or queenside")
	return value


def _suffix(*, check: bool, checkmate: bool) -> str:
	if checkmate:
		return ", checkmate"
	if check:
		return ", check"
	return ""


def describe_move_facts(
	*,
	color: str,
	piece: str,
	from_square: str | None,
	to_square: str,
	capture: bool | None,
	captured_piece: str | None,
	castling: str | None = None,
	promotion: str | None = None,
	en_passant: bool = False,
	check: bool = False,
	checkmate: bool = False,
	move_number: int | None = None,
	verbosity: Verbosity = Verbosity.STANDARD,
) -> str:
	"""Name one move at the requested verbosity; the color is always present."""
	verbosity = verbosity_from_setting(verbosity)
	side = _named(color)
	piece = piece or "piece"
	subject = f"{side} {piece}"
	if castling is not None:
		text = f"{side} castles {_castling_side(castling)}"
	elif capture is None:
		text = f"{subject} moved from {from_square} to {to_square}"
	else:
		if capture:
			target = f"the {captured_piece}" if captured_piece else "a piece"
			origin = (
				f"from {from_square} "
				if from_square and verbosity is Verbosity.BEGINNER
				else ""
			)
			if verbosity is Verbosity.ADVANCED:
				text = f"{subject} {origin}takes {to_square}"
			else:
				rule = "en passant " if en_passant else ""
				text = f"{subject} {origin}captures {target} {rule}on {to_square}"
		elif verbosity is Verbosity.INTERMEDIATE:
			text = f"{subject} {to_square}"
		elif from_square is None:
			text = f"{subject} to {to_square}"
		else:
			text = f"{subject} from {from_square} to {to_square}"
		if promotion:
			text += f" and becomes a {promotion}"
	text += _suffix(check=check, checkmate=checkmate)
	return text


def describe_move(record: MoveRecord, verbosity: Verbosity = Verbosity.STANDARD) -> str:
	"""Name a recorded move; the record already carries its number and color."""
	if not isinstance(record, MoveRecord):
		raise TypeError("A move record is required")
	verbosity = verbosity_from_setting(verbosity)
	if verbosity is Verbosity.ADVANCED:
		text = f"{_named(record.color)} {record.san}"
		if record.en_passant:
			text += " en passant"
		return text
	return describe_move_facts(
		color=record.color,
		piece=record.piece_name,
		from_square=record.from_square,
		to_square=record.to_square,
		capture=record.capture,
		captured_piece=record.captured_piece,
		castling=record.castling,
		promotion=record.promotion,
		en_passant=record.en_passant,
		check=record.check,
		checkmate=record.checkmate,
		move_number=record.move_number,
		verbosity=verbosity,
	)


def describe_uci_moves(
	root_fen: str,
	uci_moves,
	verbosity: Verbosity = Verbosity.STANDARD,
) -> tuple[str, ...]:
	"""Name every move of a line, replaying it from the exact root position."""
	return tuple(describe_move(record, verbosity) for record in describe_uci_line(root_fen, uci_moves))


def describe_san(
	san: str,
	*,
	color: str,
	move_number: int = 1,
	verbosity: Verbosity = Verbosity.STANDARD,
) -> str:
	"""Name one SAN move when no position is available; unknown facts are omitted."""
	if not isinstance(san, str) or not san.strip():
		raise ValueError("Standard algebraic notation is required")
	value = san.strip()
	if verbosity_from_setting(verbosity) is Verbosity.ADVANCED:
		return f"{_named(color)} {value.replace('0', 'O')}"
	checkmate = value.endswith("#")
	check = checkmate or value.endswith("+")
	if check:
		value = value[:-1]
	castle = value.replace("0", "O")
	if castle in ("O-O", "O-O-O"):
		return describe_move_facts(
			color=color,
			piece="king",
			from_square=None,
			to_square="",
			capture=False,
			captured_piece=None,
			castling="kingside" if castle == "O-O" else "queenside",
			check=check,
			checkmate=checkmate,
			move_number=move_number,
			verbosity=verbosity,
		)
	en_passant = value.endswith(" e.p.")
	if en_passant:
		value = value[:-5].rstrip()
	promotion = None
	match = re.search(r"=([QRBN])$", value)
	if match:
		promotion = _PROMOTION_NAMES[match.group(1)]
		value = value[: match.start()]
	if len(value) < 2 or not re.fullmatch(r"[a-h][1-8]", value[-2:]):
		return f"{_named(color)} move {san}"
	destination = value[-2:]
	prefix = value[:-2]
	capture = "x" in prefix
	prefix = prefix.replace("x", "")
	piece = "pawn"
	if prefix and prefix[0] in _PIECE_NAMES:
		piece = _PIECE_NAMES[prefix[0]]
	return describe_move_facts(
		color=color,
		piece=piece,
		from_square=None,
		to_square=destination,
		capture=capture,
		captured_piece=None,
		promotion=promotion,
		en_passant=en_passant,
		check=check,
		checkmate=checkmate,
		move_number=move_number,
		verbosity=verbosity,
	)


def format_history_move(record: MoveRecord, verbosity: Verbosity = Verbosity.STANDARD) -> str:
	"""Name a reviewed move by its own number; color and piece come from the record."""
	if not isinstance(record, MoveRecord):
		raise TypeError("A move record is required")
	return f"{record.move_number}. {describe_move(record, verbosity)}."


def format_navigation_move(
	record: MoveRecord, *, backward: bool, verbosity: Verbosity = Verbosity.STANDARD,
) -> str:
	"""Describe a history step as either an applied move or the move being undone."""
	if not isinstance(record, MoveRecord):
		raise TypeError("A move record is required")
	return format_history_move(record, verbosity)


def move_notation(record: MoveRecord) -> str:
	"""Standard numbered notation for interoperability output."""
	if not isinstance(record, MoveRecord):
		raise TypeError("A move record is required")
	separator = "." if record.color == "white" else "..."
	return f"{record.move_number}{separator} {record.san}"
