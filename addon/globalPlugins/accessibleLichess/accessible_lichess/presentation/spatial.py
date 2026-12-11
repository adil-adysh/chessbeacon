"""Speech and native viewer content for deterministic spatial queries."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import chess

from ..application.inspection_spec import InspectionResult
from ..application.spatial_dsl import SpatialQuery
from ..chess_core.control_zones import control_zones_for, default_connectivity
from ..chess_core.position_facts import SquareControl, square_color_name
from ..chess_core.regions import QUADRANT_NAMES, regions_for_square, resolve_region
from ..chess_core.spatial import (
	ControlClass,
	LegalDestination,
	SpatialFacts,
	classify_control,
	controllers_for,
)

_BOTH = (chess.WHITE, chess.BLACK)


def _color(value: str | None) -> chess.Color | None:
	return {"white": chess.WHITE, "black": chess.BLACK}.get(value or "")


def _piece_type(value: str | None) -> chess.PieceType | None:
	return None if value is None else chess.PIECE_NAMES.index(value.rstrip("s"))


def _side(color: chess.Color) -> str:
	return chess.COLOR_NAMES[color].capitalize()


def _squares(squares: Iterable[chess.Square]) -> str:
	return ", ".join(map(chess.square_name, sorted(squares))) or "none"


def _piece(piece: chess.Piece | None) -> str:
	return "empty" if piece is None else f"{_side(piece.color)} {chess.piece_name(piece.piece_type)}"


def _control_line(fact: SquareControl, sides: tuple[chess.Color, ...]) -> str:
	parts = [f"{chess.square_name(fact.square)}. {_piece(fact.occupant)}. {classify_control(fact).value}."]
	for side in sides:
		pieces = controllers_for(fact, side)
		names = ", ".join(
			f"{chess.piece_name(entry.piece.piece_type)} on {chess.square_name(entry.square)}"
			+ (" (pinned)" if entry.pinned else "")
			for entry in pieces
		) or "none"
		pawns = sum(entry.piece.piece_type == chess.PAWN for entry in pieces)
		parts.append(f"{_side(side)} controllers ({len(pieces)}): {names}. Pawn controllers: {pawns}.")
	return " ".join(parts)


@dataclass(frozen=True)
class SpatialReport:
	title: str
	summary: str
	lines: tuple[str, ...]

	def present(self, detail: str | None) -> InspectionResult:
		return InspectionResult(self.summary, "\n".join(self.lines), self.title, detail == "full")


def _distribution(facts: SpatialFacts, squares: frozenset[chess.Square]) -> str:
	counts = facts.partition(squares)
	return " ".join(f"{kind.value.capitalize()}: {counts[kind]}." for kind in ControlClass)


def _reach(
	facts: SpatialFacts, squares: frozenset[chess.Square], query: SpatialQuery | None = None,
) -> tuple[LegalDestination, ...]:
	if query is None:
		return facts.legal_destinations(squares)
	return facts.legal_destinations(
		squares, piece_type=_piece_type(query.piece_type), occupancy=query.occupancy,
		movement=query.movement, classification=query.control,
	)


def _move_lines(moves: tuple[LegalDestination, ...]) -> tuple[str, ...]:
	return tuple(
		f"{chess.square_name(entry.move.to_square)}: {_piece(entry.piece)} from "
		f"{chess.square_name(entry.move.from_square)} ({entry.san})."
		for entry in moves
	)


def _region_summary(facts: SpatialFacts, squares: frozenset[chess.Square], sides: tuple[chess.Color, ...]) -> str:
	return " ".join(
		f"{_side(side)} controls {facts.metrics(squares, side).controlled} squares."
		for side in sides
	)


def _area_details(
	facts: SpatialFacts, squares: frozenset[chess.Square], sides: tuple[chess.Color, ...],
) -> tuple[str, ...]:
	pieces = [facts.controls[square].occupant for square in squares]
	lines = [f"Squares ({len(squares)}): {_squares(squares)}.", f"Empty squares: {pieces.count(None)}."]
	lines.append(_distribution(facts, squares))
	for side in sides:
		for kind in chess.PIECE_TYPES:
			present = pieces.count(chess.Piece(kind, side))
			influence = sum(
				any(c.piece.piece_type == kind for c in controllers_for(facts.controls[square], side))
				for square in squares
			)
			lines.append(
				f"{_side(side)} {chess.piece_name(kind)}: {present} inside, controlling {influence} squares."
			)
	lines.append(f"Legal accessibility for {_side(facts.turn)}.")
	lines.extend(_move_lines(_reach(facts, squares)) or ("No legal moves into this area.",))
	return tuple(lines)


def inspect_spatial(fen: str, query: SpatialQuery) -> InspectionResult:
	board = chess.Board(fen)
	facts = SpatialFacts(board)
	regions = query.regions
	squares = resolve_region(board, () if regions == ("quadrants",) else regions)
	if query.square is not None:
		squares = squares & {query.square}
	color = _color(query.color)
	sides = _BOTH if color is None else (color,)
	label = " and ".join(regions) if regions else "Board"
	title = f"Spatial analysis — {query.action}"
	if not squares:
		return SpatialReport(title, "The selected regions have no squares in common.", ()).present("full" if query.details else None)
	report = _report(board, facts, squares, sides, query, title, label)
	return report.present("full" if query.details else None)


def _report(
	board: chess.Board, facts: SpatialFacts, squares: frozenset[chess.Square],
	sides: tuple[chess.Color, ...], query: SpatialQuery, title: str, label: str,
) -> SpatialReport:
	match query.action:
		case "square" | "control" if query.square is not None:
			fact = facts.controls[query.square]
			summary = _control_line(fact, sides)
			if query.action == "control":
				return SpatialReport(title, summary, (summary,))
			memberships = regions_for_square(board, query.square)
			if _color(query.color) is not None and _color(query.color) != facts.turn:
				access = (
					(f"Legal accessibility is unavailable for {str(query.color).capitalize()}. "
					 f"{_side(facts.turn)} to move."),
				)
			else:
				access = _move_lines(_reach(facts, squares)) or ("No legal moves reach this square.",)
			lines = (
				f"{chess.square_name(query.square)} is a {square_color_name(query.square)} square. {summary}",
				*access, f"Regions: {', '.join(memberships)}.",
			)
			brief = (
				f"{chess.square_name(query.square)}. {square_color_name(query.square).capitalize()} square. "
				f"{_piece(fact.occupant).capitalize()}. {classify_control(fact).value.capitalize()}."
			)
			return SpatialReport(title, brief if query.brief else " ".join(lines), lines)
		case "control":
			matches = facts.control_squares(
				squares, color=_color(query.color), classification=query.control,
				occupancy=query.occupancy, piece_type=_piece_type(query.piece_type),
			)
			if query.control or query.occupancy or query.piece_type is not None or _color(query.color) is not None:
				filters = " ".join(filter(None, (query.color, query.control, query.occupancy, query.piece_type)))
				count = len(matches)
				summary = f"{count} matching {'square' if count == 1 else 'squares'} in {label}."
				if not count:
					summary = f"No matching squares in {label}."
				if filters:
					summary = f"Filters: {filters}. {summary}"
				if 0 < len(matches) <= 12 and not query.brief:
					summary += f" {_squares(fact.square for fact in matches)}."
			else:
				summary = f"{_region_summary(facts, squares, sides)} {_distribution(facts, squares)}"
			lines = tuple(_control_line(fact, sides) for fact in matches)
			return SpatialReport(title, summary, (summary, *lines))
		case "access":
			if _color(query.color) is not None and _color(query.color) != facts.turn:
				summary = f"Legal accessibility is unavailable for {str(query.color).capitalize()}. " f"{_side(facts.turn)} to move."
				return SpatialReport(title, summary, (summary,))
			moves = _reach(facts, squares, query)
			if not moves:
				return SpatialReport(title, "No matching legal moves.", ())
			count = len({entry.move.to_square for entry in moves})
			summary = f"{_side(facts.turn)} has {len(moves)} legal moves reaching {count} squares."
			lines = _move_lines(moves)
			if not query.brief and (query.square is not None or query.regions and len(moves) <= 8):
				summary += " " + " ".join(lines)
			return SpatialReport(title, summary, lines)
		case "region":
			if not query.regions or query.regions == ("quadrants",):
				names = QUADRANT_NAMES if query.regions else ("center", "extended-center", "queenside", "kingside")
				lines = tuple(f"{name.capitalize()}. {_region_summary(facts, resolve_region(board, (name,)), sides)}"
					for name in names)
				details = tuple(
					line
					for name in names
					for line in (name.capitalize(), *_area_details(facts, resolve_region(board, (name,)), sides))
				) if query.details else lines
				return SpatialReport(title, " ".join(lines), details)
			summary = f"{label.capitalize()}. {_region_summary(facts, squares, sides)} {_distribution(facts, squares)}"
			return SpatialReport(title, summary, _area_details(facts, squares, sides))
		case "space":
			metrics = tuple(facts.metrics(squares, side) for side in sides)
			metric_names = (
				("controlled", "controlled squares"), ("exclusive", "exclusive squares"),
				("empty_controlled", "empty controlled squares"), ("extended_center", "extended-center squares"),
				("opposing_territory", "squares controlled in opposing territory"),
				("pawns_in_opposing_territory", "pawns in opposing territory"),
			)
			lines = tuple(
				f"{_side(side)}: " + ", ".join(f"{getattr(metric, key)} {name}" for key, name in metric_names) + "."
				for side, metric in zip(sides, metrics, strict=True)
			)
			if len(metrics) == 1:
				return SpatialReport(title, lines[0], lines)
			comparisons = []
			for key, name in metric_names:
				difference = getattr(metrics[0], key) - getattr(metrics[1], key)
				if difference:
					side = chess.WHITE if difference > 0 else chess.BLACK
					comparisons.append(f"{_side(side)} has {abs(difference)} more {name}.")
			return SpatialReport(title, " ".join(comparisons) or "Both sides have equal spatial measurements.", lines)
		case "zones":
			return _zones(board, facts, sides, query, title)
		case _:
			raise ValueError(f"Unknown spatial family: {query.action}")


def _zones(
	board: chess.Board, facts: SpatialFacts, sides: tuple[chess.Color, ...], query: SpatialQuery, title: str,
) -> SpatialReport:
	connectivity = query.connectivity or default_connectivity(board, query.regions)
	if query.control in ("contested", "uncontrolled", "balanced"):
		categories = (query.control,)
	elif query.control is None and _color(query.color) is None:
		categories = tuple(kind.value for kind in ControlClass)
	else:
		categories = tuple(
			f"{_side(side).lower()}-{query.control}" if query.control else _side(side).lower()
			for side in sides
		)
	summaries = []
	lines = []
	for category in categories:
		zones = control_zones_for(
			board, category, regions=query.regions, connectivity=connectivity,
			occupancy=query.occupancy, facts=facts,
		)
		label = category.capitalize()
		summaries.append(f"{label}: {len(zones)} zone{'s' if len(zones) != 1 else ''}.")
		if not zones:
			lines.append(f"{label}: no matching zones.")
		for number, zone in enumerate(zones, 1):
			where = ", ".join(zone.location_regions[:3])
			lines.append(f"{label} zone {number}. {zone.size} squares. Location: {where}.")
			lines.extend(_area_details(facts, zone.squares, sides))
			lines.extend(_control_line(fact, sides) for fact in zone.square_controls)
	summary = " ".join(summaries)
	return SpatialReport(title, summary, (f"{connectivity.capitalize()} connectivity.", summary, *lines))
