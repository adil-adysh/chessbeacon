"""Connected-component and control-zone spatial analysis over board positions."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

import chess

from .position_facts import SquareControl
from .regions import containing_regions, is_single_color_region, resolve_region
from .spatial import ControlClass, LegalDestination, SpatialFacts, matches_control


class Connectivity(StrEnum):
	ORTHOGONAL = "orthogonal"
	DIAGONAL = "diagonal"
	ADJACENT = "adjacent"


class ControlFilter(StrEnum):
	WHITE = "white"
	BLACK = "black"
	WHITE_EXCLUSIVE = "white-exclusive"
	BLACK_EXCLUSIVE = "black-exclusive"
	CONTESTED = "contested"
	UNCONTROLLED = "uncontrolled"
	WHITE_SUPERIOR = "white-superior"
	BLACK_SUPERIOR = "black-superior"
	BALANCED = "balanced"


class OccupancyFilter(StrEnum):
	EMPTY = "empty"
	OCCUPIED = "occupied"


_ORTHOGONAL_STEPS: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))
_DIAGONAL_STEPS: tuple[tuple[int, int], ...] = ((1, 1), (1, -1), (-1, 1), (-1, -1))
_ADJACENT_STEPS: tuple[tuple[int, int], ...] = _ORTHOGONAL_STEPS + _DIAGONAL_STEPS

_STEPS_BY_CONNECTIVITY: dict[Connectivity, tuple[tuple[int, int], ...]] = {
	Connectivity.ORTHOGONAL: _ORTHOGONAL_STEPS,
	Connectivity.DIAGONAL: _DIAGONAL_STEPS,
	Connectivity.ADJACENT: _ADJACENT_STEPS,
}


def _validate_square(square: chess.Square) -> chess.Square:
	if not isinstance(square, int) or isinstance(square, bool) or square not in range(64):
		raise ValueError(f"Invalid chess square: {square!r}")
	return square


def _square_sort_key(square: chess.Square) -> tuple[int, int]:
	return (chess.square_file(square), chess.square_rank(square))


def sort_squares(squares: Iterable[chess.Square]) -> tuple[chess.Square, ...]:
	"""Return validated unique squares ordered deterministically by file then rank."""
	unique = {_validate_square(square) for square in squares}
	return tuple(sorted(unique, key=_square_sort_key))


def normalize_connectivity(connectivity: Connectivity | str) -> Connectivity:
	"""Normalize a connectivity name or enum value."""
	if isinstance(connectivity, Connectivity):
		return connectivity
	if not isinstance(connectivity, str):
		raise TypeError(f"Connectivity must be a string or Connectivity, got {type(connectivity).__name__}")
	normalized = connectivity.strip().lower()
	try:
		return Connectivity(normalized)
	except ValueError as error:
		raise ValueError(f"Invalid connectivity: {connectivity!r}") from error


def normalize_control_filter(control_filter: ControlFilter | ControlClass | str) -> ControlFilter:
	"""Normalize a control filter or ControlClass value."""
	if isinstance(control_filter, ControlFilter):
		return control_filter
	if isinstance(control_filter, ControlClass):
		return ControlFilter(control_filter.value)
	if not isinstance(control_filter, str):
		raise TypeError(
			f"Control filter must be a string or ControlFilter, got {type(control_filter).__name__}"
		)
	normalized = control_filter.strip().lower()
	try:
		return ControlFilter(normalized)
	except ValueError as error:
		raise ValueError(f"Invalid control filter: {control_filter!r}") from error


def normalize_occupancy_filter(occupancy: OccupancyFilter | str) -> OccupancyFilter:
	"""Normalize an occupancy filter value."""
	if isinstance(occupancy, OccupancyFilter):
		return occupancy
	if not isinstance(occupancy, str):
		raise TypeError(
			f"Occupancy filter must be a string or OccupancyFilter, got {type(occupancy).__name__}"
		)
	normalized = occupancy.strip().lower()
	try:
		return OccupancyFilter(normalized)
	except ValueError as error:
		raise ValueError(f"Invalid occupancy filter: {occupancy!r}") from error


def connected_neighbors(
	square: chess.Square,
	connectivity: Connectivity | str = Connectivity.ORTHOGONAL,
) -> tuple[chess.Square, ...]:
	"""Return valid board squares directly connected to ``square`` under ``connectivity``."""
	target = _validate_square(square)
	mode = normalize_connectivity(connectivity)
	file_idx = chess.square_file(target)
	rank_idx = chess.square_rank(target)
	neighbors: list[chess.Square] = []
	for df, dr in _STEPS_BY_CONNECTIVITY[mode]:
		nf = file_idx + df
		nr = rank_idx + dr
		if 0 <= nf < 8 and 0 <= nr < 8:
			neighbors.append(chess.square(nf, nr))
	return tuple(sorted(neighbors, key=_square_sort_key))


def are_connected(
	square_a: chess.Square,
	square_b: chess.Square,
	connectivity: Connectivity | str = Connectivity.ORTHOGONAL,
) -> bool:
	"""Return True if two distinct squares share an edge/corner per ``connectivity``."""
	a = _validate_square(square_a)
	b = _validate_square(square_b)
	mode = normalize_connectivity(connectivity)
	if a == b:
		return False
	df = abs(chess.square_file(a) - chess.square_file(b))
	dr = abs(chess.square_rank(a) - chess.square_rank(b))
	if mode is Connectivity.ORTHOGONAL:
		return df + dr == 1
	if mode is Connectivity.DIAGONAL:
		return df == 1 and dr == 1
	return max(df, dr) == 1


def connected_components(
	squares: Iterable[chess.Square],
	connectivity: Connectivity | str = Connectivity.ORTHOGONAL,
) -> tuple[frozenset[chess.Square], ...]:
	"""Partition ``squares`` into connected components under ``connectivity``."""
	if isinstance(squares, (str, bytes)):
		raise TypeError("Squares must be an iterable of chess squares, not str or bytes.")
	mode = normalize_connectivity(connectivity)
	remaining = {_validate_square(square) for square in squares}
	if not remaining:
		return ()

	steps = _STEPS_BY_CONNECTIVITY[mode]
	components: list[frozenset[chess.Square]] = []

	for start in sorted(remaining, key=_square_sort_key):
		if start not in remaining:
			continue
		remaining.remove(start)
		queue: deque[chess.Square] = deque([start])
		component: list[chess.Square] = [start]
		while queue:
			current = queue.popleft()
			cf = chess.square_file(current)
			cr = chess.square_rank(current)
			for df, dr in steps:
				nf = cf + df
				nr = cr + dr
				if 0 <= nf < 8 and 0 <= nr < 8:
					neighbor = chess.square(nf, nr)
					if neighbor in remaining:
						remaining.remove(neighbor)
						queue.append(neighbor)
						component.append(neighbor)
		components.append(frozenset(component))

	components.sort(key=lambda comp: (-len(comp), min(_square_sort_key(sq) for sq in comp)))
	return tuple(components)


def default_connectivity(board: chess.Board, regions: Sequence[str] = ()) -> Connectivity:
	"""Return default zone connectivity: diagonal for single-color complexes, else orthogonal."""
	return Connectivity.DIAGONAL if is_single_color_region(board, regions) else Connectivity.ORTHOGONAL


def _matches_classification(fact: SquareControl, control_filter: ControlFilter) -> bool:
	color, _, relation = control_filter.value.partition("-")
	if color in {"white", "black"}:
		return matches_control(fact, color == "white", relation or None)
	return matches_control(fact, None, color)


def _effective_piece_color(
	control_filter: ControlFilter,
	piece_color: chess.Color | None,
) -> chess.Color | None:
	if piece_color is not None:
		return piece_color
	if control_filter in {
		ControlFilter.WHITE,
		ControlFilter.WHITE_EXCLUSIVE,
		ControlFilter.WHITE_SUPERIOR,
	}:
		return chess.WHITE
	if control_filter in {
		ControlFilter.BLACK,
		ControlFilter.BLACK_EXCLUSIVE,
		ControlFilter.BLACK_SUPERIOR,
	}:
		return chess.BLACK
	return None


def matches_control_filter(
	fact: SquareControl,
	control_filter: ControlFilter | ControlClass | str,
	*,
	piece_type: chess.PieceType | None = None,
	piece_color: chess.Color | None = None,
	occupancy: OccupancyFilter | str | None = None,
) -> bool:
	"""Return True if ``fact`` matches the requested control, occupancy, and piece-type filters.

	Control classifications always consider all opposing and friendly controllers. When
	``piece_type`` is given, it additionally requires a contribution from that piece type.
	"""
	if occupancy is not None:
		occ = normalize_occupancy_filter(occupancy)
		if occ is OccupancyFilter.EMPTY and fact.occupant is not None:
			return False
		if occ is OccupancyFilter.OCCUPIED and fact.occupant is None:
			return False

	normalized_filter = normalize_control_filter(control_filter)
	if not _matches_classification(fact, normalized_filter):
		return False

	if piece_type is None:
		return True

	effective_color = _effective_piece_color(normalized_filter, piece_color)
	if effective_color is chess.WHITE:
		return any(ctrl.piece.piece_type == piece_type for ctrl in fact.white_controllers)
	if effective_color is chess.BLACK:
		return any(ctrl.piece.piece_type == piece_type for ctrl in fact.black_controllers)
	return any(
		ctrl.piece.piece_type == piece_type
		for ctrl in (*fact.white_controllers, *fact.black_controllers)
	)


def filter_control_squares(
	facts: SpatialFacts,
	squares: frozenset[chess.Square],
	control_filter: ControlFilter | ControlClass | str,
	*,
	piece_type: chess.PieceType | None = None,
	piece_color: chess.Color | None = None,
	occupancy: OccupancyFilter | str | None = None,
) -> frozenset[chess.Square]:
	"""Filter ``squares`` according to ``control_filter``, ``piece_type``, and ``occupancy``."""
	return frozenset(
		square
		for square in squares
		if matches_control_filter(
			facts.controls[square],
			control_filter,
			piece_type=piece_type,
			piece_color=piece_color,
			occupancy=occupancy,
		)
	)


@dataclass(frozen=True)
class ControlZone:
	"""Connected component of squares sharing a control characteristic."""

	category: ControlFilter
	connectivity: Connectivity
	squares: frozenset[chess.Square]
	ordered_squares: tuple[chess.Square, ...]
	size: int
	location_regions: tuple[str, ...]
	occupants: tuple[tuple[chess.Square, chess.Piece], ...]
	square_controls: tuple[SquareControl, ...]
	white_pawn_squares: tuple[chess.Square, ...]
	black_pawn_squares: tuple[chess.Square, ...]
	legal_destinations: tuple[LegalDestination, ...]


def build_control_zone(
	board: chess.Board,
	facts: SpatialFacts,
	squares: frozenset[chess.Square],
	category: ControlFilter | ControlClass | str,
	connectivity: Connectivity | str,
) -> ControlZone:
	"""Assemble factual details for one connected control zone without mutating ``board``."""
	normalized_category = normalize_control_filter(category)
	normalized_connectivity = normalize_connectivity(connectivity)
	ordered = sort_squares(squares)
	controls = tuple(facts.controls[square] for square in ordered)
	occupants = tuple(
		(control.square, control.occupant)
		for control in controls
		if control.occupant is not None
	)
	white_pawns = tuple(
		control.square
		for control in controls
		if any(ctrl.piece.piece_type == chess.PAWN for ctrl in control.white_controllers)
	)
	black_pawns = tuple(
		control.square
		for control in controls
		if any(ctrl.piece.piece_type == chess.PAWN for ctrl in control.black_controllers)
	)
	legal_moves = tuple(
		destination
		for destination in facts.moves
		if destination.move.to_square in squares
	)
	return ControlZone(
		category=normalized_category,
		connectivity=normalized_connectivity,
		squares=squares,
		ordered_squares=ordered,
		size=len(ordered),
		location_regions=containing_regions(board, squares),
		occupants=occupants,
		square_controls=controls,
		white_pawn_squares=white_pawns,
		black_pawn_squares=black_pawns,
		legal_destinations=legal_moves,
	)


def control_zones_for(
	board: chess.Board,
	control_filter: ControlFilter | ControlClass | str,
	*,
	regions: Sequence[str] = (),
	connectivity: Connectivity | str | None = None,
	piece_type: chess.PieceType | None = None,
	piece_color: chess.Color | None = None,
	occupancy: OccupancyFilter | str | None = None,
	facts: SpatialFacts | None = None,
) -> tuple[ControlZone, ...]:
	"""Compute connected control zones matching ``control_filter`` within ``regions``."""
	region_squares = resolve_region(board, regions)
	effective_connectivity = (
		default_connectivity(board, regions)
		if connectivity is None
		else normalize_connectivity(connectivity)
	)
	spatial_facts = SpatialFacts(board) if facts is None else facts
	normalized_filter = normalize_control_filter(control_filter)
	matching = filter_control_squares(
		spatial_facts,
		region_squares,
		normalized_filter,
		piece_type=piece_type,
		piece_color=piece_color,
		occupancy=occupancy,
	)
	components = connected_components(matching, effective_connectivity)
	return tuple(
		build_control_zone(board, spatial_facts, component, normalized_filter, effective_connectivity)
		for component in components
	)


def all_control_zones(
	board: chess.Board,
	*,
	regions: Sequence[str] = (),
	connectivity: Connectivity | str | None = None,
	piece_type: chess.PieceType | None = None,
	occupancy: OccupancyFilter | str | None = None,
	facts: SpatialFacts | None = None,
) -> dict[ControlClass, tuple[ControlZone, ...]]:
	"""Compute connected control zones for all four primary control classifications."""
	spatial_facts = SpatialFacts(board) if facts is None else facts
	return {
		control_class: control_zones_for(
			board,
			control_class,
			regions=regions,
			connectivity=connectivity,
			piece_type=piece_type,
			occupancy=occupancy,
			facts=spatial_facts,
		)
		for control_class in ControlClass
	}
