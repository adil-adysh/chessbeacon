"""Structured facts produced by deterministic spatial inspection."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PieceReference:
	color: bool
	piece_type: int
	square: int
	pinned: bool = False


@dataclass(frozen=True)
class SquareInspectionFact:
	square: int
	occupant_color: bool | None
	occupant_type: int | None
	control: str
	white_controllers: tuple[PieceReference, ...] = ()
	black_controllers: tuple[PieceReference, ...] = ()


@dataclass(frozen=True)
class LegalMoveFact:
	from_square: int
	to_square: int
	color: bool
	piece_type: int
	san: str
	capture: bool
	promotion: int | None


@dataclass(frozen=True)
class SpatialZoneFact:
	classification: str
	squares: tuple[int, ...]


@dataclass(frozen=True)
class SpatialInspectionResult:
	"""Position facts relevant to one spatial query, before speech formatting."""

	action: str
	region_squares: tuple[int, ...]
	matching_squares: tuple[int, ...]
	square_facts: tuple[SquareInspectionFact, ...]
	legal_moves: tuple[LegalMoveFact, ...] = ()
	zones: tuple[SpatialZoneFact, ...] = ()
	control_partition: tuple[tuple[str, int], ...] = ()
