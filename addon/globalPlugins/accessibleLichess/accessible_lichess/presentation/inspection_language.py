"""Shared natural-language primitives for deterministic chess board inspection."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import chess

from ..chess_core.position_facts import ControllerInfo, RayReach

__all__ = [
	"color_name",
	"compress_squares_by_rank",
	"format_control_status",
	"format_controller",
	"format_controllers",
	"format_count",
	"format_empty_result",
	"format_piece",
	"format_piece_list",
	"format_piece_type",
	"format_ray_reach",
	"format_relationship",
	"format_square_list",
	"format_square_set",
	"format_unavailable",
]


def color_name(color: chess.Color, *, capitalized: bool = False) -> str:
	"""Return the spoken color name for a chess side."""
	name = "white" if color == chess.WHITE else "black"
	return name.capitalize() if capitalized else name


def format_count(count: int, singular: str, plural: str | None = None) -> str:
	"""Format a count with grammatically matched singular or plural noun."""
	noun = singular if count == 1 else (plural or f"{singular}s")
	return f"{count} {noun}"


def compress_squares_by_rank(
	squares: Iterable[chess.Square],
	*,
	empty_text: str = "No squares",
) -> str:
	"""Group squares by rank 1..8 and compress contiguous files into spoken ranges."""
	unique = sorted(set(squares))
	if not unique:
		return empty_text
	by_rank: dict[int, list[int]] = {}
	for sq in unique:
		by_rank.setdefault(chess.square_rank(sq), []).append(chess.square_file(sq))
	rank_parts: list[str] = []
	for rank_idx in sorted(by_rank):
		files = sorted(by_rank[rank_idx])
		ranges: list[str] = []
		start = prev = files[0]
		for file_idx in files[1:]:
			if file_idx == prev + 1:
				prev = file_idx
			else:
				ranges.append(_format_file_range(start, prev, rank_idx + 1))
				start = prev = file_idx
		ranges.append(_format_file_range(start, prev, rank_idx + 1))
		rank_parts.append(f"Rank {rank_idx + 1}: {', '.join(ranges)}")
	return ". ".join(rank_parts)


def _format_file_range(start_file: int, end_file: int, rank_num: int) -> str:
	start_name = f"{chess.FILE_NAMES[start_file]}{rank_num}"
	if start_file == end_file:
		return start_name
	end_name = f"{chess.FILE_NAMES[end_file]}{rank_num}"
	return f"{start_name} through {end_name}"


def format_square_list(
	squares: Iterable[chess.Square],
	*,
	empty_text: str = "none",
	sort: bool = True,
) -> str:
	"""Format squares as comma-separated coordinate names in canonical rank/file order."""
	ordered = sorted(set(squares)) if sort else list(squares)
	if not ordered:
		return empty_text
	return ", ".join(chess.square_name(sq) for sq in ordered)


def format_square_set(
	squares: Iterable[chess.Square],
	*,
	compress_above: int = 8,
	empty_text: str = "none",
) -> str:
	"""Format a square set, compressing by rank once it exceeds ``compress_above``."""
	ordered = sorted(set(squares))
	if not ordered:
		return empty_text
	if len(ordered) > compress_above:
		return compress_squares_by_rank(ordered)
	return ", ".join(chess.square_name(sq) for sq in ordered)


def format_piece_type(
	piece: chess.Piece | None,
	*,
	capitalized: bool = False,
	empty_text: str = "empty",
) -> str:
	"""Format a piece's color and type without square coordinates."""
	if piece is None:
		return empty_text
	side = color_name(piece.color, capitalized=capitalized)
	return f"{side} {chess.piece_name(piece.piece_type)}"


def format_piece(
	square: chess.Square,
	piece: chess.Piece,
	*,
	include_color: bool = True,
	capitalized: bool = True,
) -> str:
	"""Format an unambiguous piece identity on a square."""
	piece_name = chess.piece_name(piece.piece_type)
	if include_color:
		label = f"{color_name(piece.color, capitalized=capitalized)} {piece_name}"
	else:
		label = piece_name.capitalize() if capitalized else piece_name
	return f"{label} on {chess.square_name(square)}"


def format_piece_list(
	items: Iterable[tuple[chess.Square, chess.Piece]],
	*,
	include_color: bool = True,
	capitalized: bool = True,
	empty_text: str = "none",
) -> str:
	"""Format a sequence of ``(square, piece)`` pairs."""
	formatted = [
		format_piece(sq, piece, include_color=include_color, capitalized=capitalized)
		for sq, piece in items
	]
	return ", ".join(formatted) or empty_text


def format_controller(
	controller: ControllerInfo,
	*,
	include_color: bool = False,
	capitalized: bool = False,
) -> str:
	"""Format one geometric controller with optional pin qualification."""
	label = format_piece(
		controller.square,
		controller.piece,
		include_color=include_color,
		capitalized=capitalized,
	)
	if controller.pinned:
		return f"{label} (pinned)"
	return label


def format_controllers(
	controllers: Sequence[ControllerInfo],
	*,
	include_color: bool = False,
	capitalized: bool = False,
	empty_text: str = "none",
) -> str:
	"""Format a sequence of geometric controllers."""
	if not controllers:
		return empty_text
	return ", ".join(
		format_controller(ctrl, include_color=include_color, capitalized=capitalized)
		for ctrl in controllers
	)


def _join_natural(items: Sequence[str]) -> str:
	if len(items) == 1:
		return items[0]
	if len(items) == 2:
		return f"{items[0]} and {items[1]}"
	return ", ".join(items[:-1]) + f", and {items[-1]}"


def format_relationship(
	verb: str,
	actors: Sequence[ControllerInfo],
	*,
	include_color: bool = True,
	empty_text: str | None = None,
) -> str:
	"""Format an explicit subject/relationship/actor phrase such as 'Attacked by ...'."""
	if not actors:
		return empty_text if empty_text is not None else f"{verb} none"
	names = [
		format_controller(actor, include_color=include_color, capitalized=include_color)
		for actor in actors
	]
	return f"{verb} {_join_natural(names)}"


def format_control_status(white_count: int, black_count: int) -> str:
	"""Return canonical control-classification wording from controller counts."""
	if white_count == 0 and black_count == 0:
		return "uncontrolled"
	if white_count > 0 and black_count == 0:
		return "controlled only by White"
	if black_count > 0 and white_count == 0:
		return "controlled only by Black"
	return "contested"


def format_ray_reach(ray: RayReach, *, subject_label: str | None = None) -> str:
	"""Format one geometric ray's open reach and first obstruction."""
	if ray.piece is not None:
		owner = format_piece(ray.square, ray.piece, include_color=True, capitalized=True)
	elif subject_label is not None:
		owner = subject_label
	else:
		owner = chess.square_name(ray.square)
	if ray.blocked_by is not None:
		blocker_sq, blocker = ray.blocked_by
		reach = f"reaches {chess.square_name(ray.open_squares[-1])} then " if ray.open_squares else ""
		return (
			f"{owner} {ray.direction}: {reach}blocked at {chess.square_name(blocker_sq)} "
			f"by {format_piece_type(blocker)}"
		)
	if ray.open_squares:
		return f"{owner} {ray.direction}: clear through {chess.square_name(ray.open_squares[-1])}"
	return f"{owner} {ray.direction}"


def format_unavailable(subject: str, reason: str) -> str:
	"""Explain why an analytical fact is unavailable rather than absent."""
	return f"{subject} is unavailable ({reason})."


def format_empty_result(message: str) -> str:
	"""Ensure an empty query result is stated explicitly with domain context."""
	text = message.strip()
	if not text:
		raise ValueError("Empty-result explanation must not be blank.")
	return text
