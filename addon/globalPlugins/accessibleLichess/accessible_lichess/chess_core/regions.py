"""Predefined board regions, dynamic king zones, and region intersections."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import chess

ALL_SQUARES: frozenset[chess.Square] = frozenset(chess.SQUARES)

_LIGHT_SQUARES: frozenset[chess.Square] = frozenset(chess.SquareSet(chess.BB_LIGHT_SQUARES))
_DARK_SQUARES: frozenset[chess.Square] = frozenset(chess.SquareSet(chess.BB_DARK_SQUARES))

_CENTER_SQUARES: frozenset[chess.Square] = frozenset({chess.D4, chess.E4, chess.D5, chess.E5})
_EXTENDED_CENTER_SQUARES: frozenset[chess.Square] = frozenset(
	sq for sq in chess.SQUARES
	if 2 <= chess.square_file(sq) <= 5 and 2 <= chess.square_rank(sq) <= 5
)
_QUEENSIDE_SQUARES: frozenset[chess.Square] = frozenset(
	sq for sq in chess.SQUARES if chess.square_file(sq) <= 3
)
_KINGSIDE_SQUARES: frozenset[chess.Square] = frozenset(
	sq for sq in chess.SQUARES if chess.square_file(sq) >= 4
)
_WHITE_TERRITORY_SQUARES: frozenset[chess.Square] = frozenset(
	sq for sq in chess.SQUARES if chess.square_rank(sq) <= 3
)
_BLACK_TERRITORY_SQUARES: frozenset[chess.Square] = frozenset(
	sq for sq in chess.SQUARES if chess.square_rank(sq) >= 4
)

_STATIC_REGIONS: dict[str, frozenset[chess.Square]] = {
	"board": ALL_SQUARES,
	"center": _CENTER_SQUARES,
	"extended-center": _EXTENDED_CENTER_SQUARES,
	"queenside": _QUEENSIDE_SQUARES,
	"kingside": _KINGSIDE_SQUARES,
	"white-territory": _WHITE_TERRITORY_SQUARES,
	"black-territory": _BLACK_TERRITORY_SQUARES,
	"white-queenside": _QUEENSIDE_SQUARES & _WHITE_TERRITORY_SQUARES,
	"white-kingside": _KINGSIDE_SQUARES & _WHITE_TERRITORY_SQUARES,
	"black-queenside": _QUEENSIDE_SQUARES & _BLACK_TERRITORY_SQUARES,
	"black-kingside": _KINGSIDE_SQUARES & _BLACK_TERRITORY_SQUARES,
	"light": _LIGHT_SQUARES,
	"dark": _DARK_SQUARES,
	"white-light": _LIGHT_SQUARES & _WHITE_TERRITORY_SQUARES,
	"white-dark": _DARK_SQUARES & _WHITE_TERRITORY_SQUARES,
	"black-light": _LIGHT_SQUARES & _BLACK_TERRITORY_SQUARES,
	"black-dark": _DARK_SQUARES & _BLACK_TERRITORY_SQUARES,
}

FILE_REGION_NAMES: tuple[str, ...] = tuple(f"file-{letter}" for letter in chess.FILE_NAMES)
RANK_REGION_NAMES: tuple[str, ...] = tuple(f"rank-{rank}" for rank in chess.RANK_NAMES)

for _file_idx, _file_name in enumerate(FILE_REGION_NAMES):
	_STATIC_REGIONS[_file_name] = frozenset(
		sq for sq in chess.SQUARES if chess.square_file(sq) == _file_idx
	)

for _rank_idx, _rank_name in enumerate(RANK_REGION_NAMES):
	_STATIC_REGIONS[_rank_name] = frozenset(
		sq for sq in chess.SQUARES if chess.square_rank(sq) == _rank_idx
	)

_DYNAMIC_KING_REGIONS: dict[str, tuple[chess.Color, int]] = {
	"white-king-zone": (chess.WHITE, 1),
	"black-king-zone": (chess.BLACK, 1),
	"white-extended-king-zone": (chess.WHITE, 2),
	"black-extended-king-zone": (chess.BLACK, 2),
}

QUADRANT_NAMES: tuple[str, ...] = (
	"white-queenside",
	"white-kingside",
	"black-queenside",
	"black-kingside",
)

SINGLE_COLOR_REGION_NAMES: frozenset[str] = frozenset({
	"light",
	"dark",
	"white-light",
	"white-dark",
	"black-light",
	"black-dark",
})

NAMED_REGION_NAMES: tuple[str, ...] = (
	"board",
	"center",
	"extended-center",
	"queenside",
	"kingside",
	"white-territory",
	"black-territory",
	"white-queenside",
	"white-kingside",
	"black-queenside",
	"black-kingside",
	"light",
	"dark",
	"white-light",
	"white-dark",
	"black-light",
	"black-dark",
	"white-king-zone",
	"black-king-zone",
	"white-extended-king-zone",
	"black-extended-king-zone",
)

REGION_NAMES: tuple[str, ...] = NAMED_REGION_NAMES + FILE_REGION_NAMES + RANK_REGION_NAMES
_REGION_NAME_SET: frozenset[str] = frozenset(REGION_NAMES)

_AREA_LOCATION_CANDIDATES: tuple[str, ...] = (
	"center",
	"extended-center",
	"white-queenside",
	"white-kingside",
	"black-queenside",
	"black-kingside",
	"queenside",
	"kingside",
	"white-territory",
	"black-territory",
	"white-king-zone",
	"black-king-zone",
	"white-extended-king-zone",
	"black-extended-king-zone",
	"white-light",
	"white-dark",
	"black-light",
	"black-dark",
	"light",
	"dark",
	*FILE_REGION_NAMES,
	*RANK_REGION_NAMES,
	"board",
)


def region_names() -> tuple[str, ...]:
	"""Return all predefined region names in canonical order."""
	return REGION_NAMES


def is_region_name(name: str) -> bool:
	"""Return whether ``name`` identifies a predefined region."""
	if not isinstance(name, str):
		return False
	return name.strip().lower() in _REGION_NAME_SET


def _normalize_region_name(name: str) -> str:
	if not isinstance(name, str):
		raise TypeError(f"Region name must be a string, got {type(name).__name__}")
	normalized = name.strip().lower()
	if normalized not in _REGION_NAME_SET:
		raise ValueError(f"Unknown region: {name!r}")
	return normalized


def _validate_square(square: chess.Square) -> chess.Square:
	if not isinstance(square, int) or isinstance(square, bool) or square not in range(64):
		raise ValueError(f"Invalid chess square: {square!r}")
	return square


def king_zone(board: chess.Board, color: chess.Color, *, radius: int = 1) -> frozenset[chess.Square]:
	"""Return squares within ``radius`` king steps of ``color``'s king, excluding the king square."""
	if isinstance(radius, bool) or not isinstance(radius, int) or radius < 1:
		raise ValueError(f"King zone radius must be a positive integer, got {radius!r}")
	king_square = board.king(color)
	if king_square is None:
		return frozenset()
	king_file = chess.square_file(king_square)
	king_rank = chess.square_rank(king_square)
	min_file = max(0, king_file - radius)
	max_file = min(7, king_file + radius)
	min_rank = max(0, king_rank - radius)
	max_rank = min(7, king_rank + radius)
	return frozenset(
		chess.square(file_idx, rank_idx)
		for file_idx in range(min_file, max_file + 1)
		for rank_idx in range(min_rank, max_rank + 1)
		if (file_idx, rank_idx) != (king_file, king_rank)
	)


def _resolve_single(board: chess.Board, normalized_name: str) -> frozenset[chess.Square]:
	static = _STATIC_REGIONS.get(normalized_name)
	if static is not None:
		return static
	color, radius = _DYNAMIC_KING_REGIONS[normalized_name]
	return king_zone(board, color, radius=radius)


def resolve_region(board: chess.Board, names: Sequence[str] = ()) -> frozenset[chess.Square]:
	"""Resolve the intersection of predefined ``names`` for ``board`` without mutating ``board``."""
	if isinstance(names, (str, bytes)):
		raise TypeError("Region names must be a sequence of strings, not a single string.")
	normalized_names = tuple(_normalize_region_name(name) for name in names)
	if not normalized_names:
		return ALL_SQUARES
	resolved = _resolve_single(board, normalized_names[0])
	for name in normalized_names[1:]:
		resolved = resolved & _resolve_single(board, name)
	return resolved


def is_single_color_squares(squares: Iterable[chess.Square]) -> bool:
	"""Return True when ``squares`` is non-empty and every square has the same square color."""
	has_light = False
	has_dark = False
	for square in squares:
		_validate_square(square)
		if square in _LIGHT_SQUARES:
			has_light = True
		else:
			has_dark = True
		if has_light and has_dark:
			return False
	return has_light or has_dark


def is_single_color_region(board: chess.Board, names: Sequence[str] = ()) -> bool:
	"""Return True when the named region composition is a single-color square complex."""
	if isinstance(names, (str, bytes)):
		raise TypeError("Region names must be a sequence of strings, not a single string.")
	normalized_names = tuple(_normalize_region_name(name) for name in names)
	if not normalized_names:
		return False
	if any(name in SINGLE_COLOR_REGION_NAMES for name in normalized_names):
		return True
	return is_single_color_squares(resolve_region(board, normalized_names))


def regions_for_square(
	board: chess.Board,
	square: chess.Square,
	*,
	candidates: Sequence[str] | None = None,
) -> tuple[str, ...]:
	"""Return predefined region names containing ``square`` in candidate order."""
	target = _validate_square(square)
	ordered_candidates = REGION_NAMES if candidates is None else tuple(
		_normalize_region_name(name) for name in candidates
	)
	return tuple(
		name for name in ordered_candidates
		if target in _resolve_single(board, name)
	)


def containing_regions(
	board: chess.Board,
	squares: frozenset[chess.Square],
	*,
	candidates: Sequence[str] | None = None,
) -> tuple[str, ...]:
	"""Return predefined regions containing all ``squares``, ordered from tightest to broadest."""
	if not squares:
		return ()
	for square in squares:
		_validate_square(square)
	ordered_candidates = _AREA_LOCATION_CANDIDATES if candidates is None else tuple(
		_normalize_region_name(name) for name in candidates
	)
	matches: list[tuple[int, int, str]] = []
	for index, name in enumerate(ordered_candidates):
		region_squares = _resolve_single(board, name)
		if squares <= region_squares:
			matches.append((len(region_squares), index, name))
	matches.sort()
	return tuple(name for _, _, name in matches)
