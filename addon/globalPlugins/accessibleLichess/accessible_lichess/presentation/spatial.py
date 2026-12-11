"""Speech and native viewer content for deterministic spatial queries."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace

import chess

from ..application.inspection_results import (
	LegalMoveFact,
	PieceReference,
	SpatialInspectionResult,
	SpatialZoneFact,
	SquareInspectionFact,
)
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
from .inspection_language import (
	color_name,
	compress_squares_by_rank,
	format_piece_type,
	format_square_list,
)

_BOTH = (chess.WHITE, chess.BLACK)


def _color(value: str | None) -> chess.Color | None:
	return {"white": chess.WHITE, "black": chess.BLACK}.get(value or "")


def _piece_type(value: str | None) -> chess.PieceType | None:
	return None if value is None else chess.PIECE_NAMES.index(value.rstrip("s"))


def _side(color: chess.Color) -> str:
	return color_name(color, capitalized=True)


def _squares(squares: Iterable[chess.Square]) -> str:
	return format_square_list(squares)


def _spoken_list(items: Iterable[str]) -> str:
	values = tuple(items)
	if len(values) < 2:
		return "".join(values)
	if len(values) == 2:
		return f"{values[0]} and {values[1]}"
	return f"{', '.join(values[:-1])}, and {values[-1]}"


def _piece(piece: chess.Piece | None) -> str:
	return format_piece_type(piece, capitalized=True)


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
	semantic: SpatialInspectionResult | None = None

	def present(self, detail: str | None) -> InspectionResult:
		return InspectionResult(self.summary, "\n".join(self.lines), self.title, detail == "full", self.semantic)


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
	if facts.turn in sides:
		lines.append(f"Legal accessibility for {_side(facts.turn)}.")
		lines.extend(_move_lines(_reach(facts, squares)) or ("No legal moves into this area.",))
	else:
		lines.append(f"Legal access is unavailable for {_side(sides[0])}. {_side(facts.turn)} to move.")
	return tuple(lines)


def _sample_squares(squares: Iterable[chess.Square], limit: int = 3) -> str:
	ordered = sorted(set(squares))
	shown = _squares(ordered[:limit])
	remaining = len(ordered) - limit
	return f"{shown} and {remaining} more" if remaining > 0 else shown


def _regional_difference(facts: SpatialFacts, area: frozenset[chess.Square]) -> int:
	return facts.metrics(area, chess.WHITE).controlled - facts.metrics(area, chess.BLACK).controlled


def _region_feedback(
	facts: SpatialFacts, squares: frozenset[chess.Square], sides: tuple[chess.Color, ...],
	label: str, *, brief: bool,
) -> str:
	if len(squares) <= 8:
		return _small_region_feedback(facts, squares, sides, label, brief=brief)
	exclusive = {
		side: tuple(
			fact.square
			for fact in facts.control_squares(squares, color=side, classification="exclusive", occupancy="empty")
		)
		for side in sides
	}
	parts = [f"{label.capitalize()}."]
	occupant_counts = {
		side: sum(
			1 for square in squares
			if (piece := facts.controls[square].occupant) is not None and piece.color == side
		)
		for side in (chess.WHITE, chess.BLACK)
	}
	parts.append(
		f"White occupies {occupant_counts[chess.WHITE]}; Black occupies {occupant_counts[chess.BLACK]}; "
		f"empty: {len(squares) - sum(occupant_counts.values())}."
	)
	partition = facts.partition(squares)
	parts.append(
		f"White controls {facts.metrics(squares, chess.WHITE).controlled}; "
		f"Black controls {facts.metrics(squares, chess.BLACK).controlled}. "
		f"White alone: {partition[ControlClass.WHITE_EXCLUSIVE]}; "
		f"Black alone: {partition[ControlClass.BLACK_EXCLUSIVE]}; "
		f"contested: {partition[ControlClass.CONTESTED]}; "
		f"uncontrolled: {partition[ControlClass.UNCONTROLLED]}."
	)
	control = [
		f"{_side(side)} alone controls {len(found)} empty "
		f"{'square' if len(found) == 1 else 'squares'}: {_sample_squares(found)}."
		for side, found in exclusive.items() if found
	]
	if not control:
		control = ["No empty squares under exclusive control for the selected sides."]
	if control and not brief:
		parts.extend(control)
	if not brief and facts.turn in sides:
		moves = _reach(facts, squares)
		destinations = {entry.move.to_square for entry in moves}
		parts.append(f"{_side(facts.turn)} has {len(moves)} legal moves to {len(destinations)} squares here.")
	elif not brief:
		parts.append(f"Legal access is unavailable for {_side(sides[0])}. {_side(facts.turn)} to move.")
	return " ".join(parts)


def _small_region_feedback(
	facts: SpatialFacts, squares: frozenset[chess.Square], sides: tuple[chess.Color, ...], label: str,
	*, brief: bool = False,
) -> str:
	if brief:
		counts = facts.partition(squares)
		return (
			f"{label.capitalize()}: {len(squares)} squares. White controls "
			f"{facts.metrics(squares, chess.WHITE).controlled}; Black controls "
			f"{facts.metrics(squares, chess.BLACK).controlled}. White alone: "
			f"{counts[ControlClass.WHITE_EXCLUSIVE]}; Black alone: "
			f"{counts[ControlClass.BLACK_EXCLUSIVE]}; contested: "
			f"{counts[ControlClass.CONTESTED]}; uncontrolled: "
			f"{counts[ControlClass.UNCONTROLLED]}."
		)
	lines = [f"{label.capitalize()}. {len(squares)} squares."]
	occupied: dict[chess.Color, list[str]] = {chess.WHITE: [], chess.BLACK: []}
	empty = []
	for square in sorted(squares):
		piece = facts.controls[square].occupant
		name = chess.square_name(square)
		if piece is None:
			empty.append(name)
		else:
			occupied[piece.color].append(f"{_piece(piece)} on {name}.")
	for side in (chess.WHITE, chess.BLACK):
		if occupied[side]:
			lines.extend(occupied[side])
	if empty:
		lines.append(f"{_spoken_list(empty)} {'is' if len(empty) == 1 else 'are'} empty.")
	for side in (chess.WHITE, chess.BLACK):
		exclusive_empty = tuple(
			fact.square for fact in facts.control_squares(
				squares, color=side, classification="exclusive", occupancy="empty",
			)
		)
		if exclusive_empty:
			count = len(exclusive_empty)
			lines.append(
				f"{_side(side)} alone controls {count} empty "
				f"{'square' if count == 1 else 'squares'}: {_spoken_list(map(chess.square_name, exclusive_empty))}."
			)
	for control_class in ControlClass:
		members = [
			chess.square_name(square) for square in sorted(squares)
			if classify_control(facts.controls[square]) is control_class
		]
		if members:
			label = {
				ControlClass.WHITE_EXCLUSIVE: "Controlled only by White",
				ControlClass.BLACK_EXCLUSIVE: "Controlled only by Black",
				ControlClass.CONTESTED: "Contested",
				ControlClass.UNCONTROLLED: "Uncontrolled",
			}[control_class]
			lines.append(f"{label}: {_spoken_list(members)}.")
	for square in sorted(squares):
		controllers = tuple(
			entry for side in (chess.WHITE, chess.BLACK)
			for entry in controllers_for(facts.controls[square], side)
		)
		if controllers:
			names = _spoken_list(
				f"{_side(entry.piece.color)} {chess.piece_name(entry.piece.piece_type)} on "
				f"{chess.square_name(entry.square)}{' (pinned)' if entry.pinned else ''}"
				for entry in controllers
			)
			lines.append(f"Controllers of {chess.square_name(square)}: {names}.")
	moves = _reach(facts, squares) if facts.turn in sides else ()
	if moves:
		for move in moves:
			lines.append(
				f"{_piece(move.piece)} on {chess.square_name(move.move.from_square)} can legally move to "
				f"{chess.square_name(move.move.to_square)} ({move.san})."
			)
	elif facts.turn in sides:
		lines.append(f"{_side(facts.turn)} has no legal moves into the region.")
	else:
		lines.append(f"Legal access is unavailable for {_side(sides[0])}. {_side(facts.turn)} to move.")
	return " ".join(lines)


def _space_feedback(
	board: chess.Board, facts: SpatialFacts, squares: frozenset[chess.Square],
	sides: tuple[chess.Color, ...], label: str, *, brief: bool,
) -> str:
	if len(sides) == 1:
		side = sides[0]
		metrics = facts.metrics(squares, side)
		message = f"{_side(side)} controls {metrics.controlled} squares in {label.lower()}."
		if brief or not metrics.controlled:
			return message
		exclusive = facts.control_squares(squares, color=side, classification="exclusive", occupancy="empty")
		if exclusive:
			message += f" Empty squares under exclusive control include {_sample_squares(f.square for f in exclusive)}."
		return message

	areas: dict[frozenset[chess.Square], str] = {}
	for name in ("extended-center", "queenside", "kingside"):
		region = resolve_region(board, (name,))
		area = squares & region
		if area and area != squares:
			areas.setdefault(area, name if area == region else f"the {name} part of {label.lower()}")
	areas[squares] = label.lower()
	differences = sorted(
		((_regional_difference(facts, area), area, name) for area, name in areas.items()),
		key=lambda item: (item[1] == squares, -abs(item[0])),
	)
	findings = []
	for difference, area, name in differences:
		if not difference or any(area <= used for used, _ in findings):
			continue
		side = _side(chess.WHITE if difference > 0 else chess.BLACK)
		size = abs(difference)
		findings.append((area, f"{side} controls {size} more {'square' if size == 1 else 'squares'} in {name}."))
	if not findings:
		return f"Both sides control the same number of squares across the measured areas in {label.lower()}."
	return " ".join(line for _, line in findings[:1 if brief else 2])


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
	matched = tuple(fact.square for fact in facts.control_squares(
		squares, color=color, classification=query.control, occupancy=query.occupancy,
		piece_type=_piece_type(query.piece_type),
	)) if query.action == "control" else tuple(sorted(squares))
	moves: tuple[LegalDestination, ...] = ()
	if query.action == "access":
		if color is None or color == facts.turn:
			moves = _reach(facts, squares, query)
		matched = tuple(sorted({move.move.to_square for move in moves}))
	elif query.action in {"region", "square"} and facts.turn in sides:
		moves = _reach(facts, squares)
	zone_facts = ()
	if query.action == "zones":
		connectivity = query.connectivity or default_connectivity(board, query.regions)
		zone_reports = _zone_facts(board, facts, sides, replace(query, connectivity=connectivity))
		zone_facts = tuple(
			SpatialZoneFact(category, tuple(zone.ordered_squares))
			for category, zones in zone_reports for zone in zones
		)
		matched = tuple(sorted({square for zone in zone_facts for square in zone.squares}))
	semantic = SpatialInspectionResult(
		action=query.action,
		region_squares=tuple(sorted(squares)),
		matching_squares=tuple(sorted(matched)),
		square_facts=tuple(_semantic_square_fact(facts.controls[square]) for square in sorted(squares)),
		legal_moves=tuple(_semantic_move(move) for move in moves),
		zones=zone_facts,
		control_partition=tuple((kind.value, count) for kind, count in facts.partition(squares).items()),
	)
	return replace(report, semantic=semantic).present("full" if query.details else None)


def _semantic_square_fact(fact: SquareControl) -> SquareInspectionFact:
	occupant = fact.occupant
	return SquareInspectionFact(
		square=fact.square,
		occupant_color=None if occupant is None else occupant.color,
		occupant_type=None if occupant is None else occupant.piece_type,
		control=classify_control(fact).value,
		white_controllers=tuple(
			PieceReference(entry.piece.color, entry.piece.piece_type, entry.square, entry.pinned)
			for entry in controllers_for(fact, chess.WHITE)
		),
		black_controllers=tuple(
			PieceReference(entry.piece.color, entry.piece.piece_type, entry.square, entry.pinned)
			for entry in controllers_for(fact, chess.BLACK)
		),
	)


def _semantic_move(move: LegalDestination) -> LegalMoveFact:
	return LegalMoveFact(
		move.move.from_square, move.move.to_square, move.piece.color, move.piece.piece_type,
		move.san, move.capture, move.move.promotion,
	)


def _control_description(fact: SquareControl) -> str:
	match classify_control(fact):
		case ControlClass.WHITE_EXCLUSIVE:
			return "controlled by White alone"
		case ControlClass.BLACK_EXCLUSIVE:
			return "controlled by Black alone"
		case ControlClass.CONTESTED:
			return "contested"
		case ControlClass.UNCONTROLLED:
			return "uncontrolled"


def _origin_text(entry: LegalDestination) -> str:
	text = f"{chess.piece_name(entry.piece.piece_type)} from {chess.square_name(entry.move.from_square)}"
	if entry.capture or entry.move.promotion or entry.san.startswith("O-O") or entry.san.endswith(("+", "#")):
		return f"{text} ({entry.san})"
	return text


def _square_report(
	board: chess.Board, facts: SpatialFacts, square: chess.Square,
	sides: tuple[chess.Color, ...], query: SpatialQuery, title: str,
) -> SpatialReport:
	fact = facts.controls[square]
	name = chess.square_name(square).upper()
	control = _control_description(fact)
	summary = f"{name} is {'empty' if not fact.occupant else 'occupied by a ' + _piece(fact.occupant)} and {control}."
	full = _control_line(fact, sides)
	if query.action == "square":
		if facts.turn not in sides:
			access = f"Legal accessibility is unavailable for {_side(sides[0])}. {_side(facts.turn)} to move."
			move_lines = (access,)
		else:
			moves = _reach(facts, frozenset({square}))
			origins = _spoken_list(_origin_text(entry) for entry in moves)
			access = (
				f"Legal moves for {_side(facts.turn)}: {origins}."
				if origins else f"{_side(facts.turn)} has no legal moves to {name}."
			)
			move_lines = _move_lines(moves) or (access,)
		details = (
			f"{square_color_name(square).capitalize()} square. {full}",
			f"Legal access for {_side(facts.turn)}.", *move_lines,
			f"Regions: {', '.join(regions_for_square(board, square))}.",
		)
	else:
		access = ""
		details = (full,)
	actors = []
	for side in sides:
		controllers = _spoken_list(
			f"{chess.piece_name(entry.piece.piece_type)} on {chess.square_name(entry.square)}"
			+ (" (pinned)" if entry.pinned else "")
			for entry in controllers_for(fact, side)
		)
		if controllers:
			actors.append(f"{_side(side)}: {controllers}.")
	if len(sides) == 1 and not actors:
		actors.append(f"{_side(sides[0])} has no controllers.")
	if query.brief and len(sides) == 1:
		side = sides[0]
		count = len(controllers_for(fact, side))
		feedback = f"{name}: {count} {_side(side)} {'controller' if count == 1 else 'controllers'}."
	elif query.brief:
		feedback = summary
	else:
		feedback = " ".join(part for part in (summary, *actors, access) if part)
	return SpatialReport(title, feedback, details)


def _control_feedback(
	board: chess.Board, facts: SpatialFacts, squares: frozenset[chess.Square], sides: tuple[chess.Color, ...],
	query: SpatialQuery, label: str,
) -> tuple[str, tuple[SquareControl, ...]]:
	matches = facts.control_squares(
		squares, color=_color(query.color), classification=query.control,
		occupancy=query.occupancy, piece_type=_piece_type(query.piece_type),
	)
	color = _color(query.color)
	if query.control or query.occupancy or query.piece_type is not None or color is not None or query.regions:
		count = len(matches)
		noun = "square" if count == 1 else "squares"
		occupancy = f"{query.occupancy} " if query.occupancy else ""
		side = _side(color) if color is not None else None
		relationship = {
			"exclusive": f"controlled by {side} alone" if side else "under exclusive control",
			"contested": "contested",
			"uncontrolled": "uncontrolled",
			"balanced": "with equal control from both sides",
			"superior": f"with more {side} controllers" if side else "with unequal control",
			None: f"controlled by {side}" if side else "",
		}[query.control]
		piece = f" with influence from {query.piece_type}" if query.piece_type else ""
		if not count:
			return f"No matching squares in {label.lower()}.", matches
		finding = f"{count} {occupancy}{noun}{' ' + relationship if relationship else ''}{piece} in {label.lower()}."
		if query.brief:
			finding += f" {compress_squares_by_rank(fact.square for fact in matches)}."
			return finding, matches
		finding += f" {compress_squares_by_rank(fact.square for fact in matches)}."
		return finding, matches

	if len(squares) <= 8:
		groups = {}
		for fact in matches:
			groups.setdefault(classify_control(fact), []).append(fact)
		ordered = sorted(groups.values(), key=lambda group: -len(group))
		return " ".join(
			f"{_squares(fact.square for fact in group)}: {_control_description(group[0])}."
			for group in ordered[:1 if query.brief else 4]
		), matches
	counts = facts.partition(squares)
	white = facts.metrics(squares, chess.WHITE).controlled
	black = facts.metrics(squares, chess.BLACK).controlled
	comparison = "Both sides control the same number of squares." if white == black else (
		f"{_side(chess.WHITE if white > black else chess.BLACK)} controls "
		f"{abs(white - black)} more squares."
	)
	finding = (
		f"{comparison} White controls {white} squares; Black controls {black}. "
		f"White alone: {counts[ControlClass.WHITE_EXCLUSIVE]}. "
		f"Black alone: {counts[ControlClass.BLACK_EXCLUSIVE]}. "
		f"Contested: {counts[ControlClass.CONTESTED]}. "
		f"Uncontrolled: {counts[ControlClass.UNCONTROLLED]}."
	)
	summary = finding
	return summary, matches


def _access_report(
	facts: SpatialFacts, squares: frozenset[chess.Square], query: SpatialQuery, title: str,
) -> SpatialReport:
	if _color(query.color) is not None and _color(query.color) != facts.turn:
		summary = f"Legal accessibility is unavailable for {str(query.color).capitalize()}. {_side(facts.turn)} to move."
		return SpatialReport(title, summary, (summary,))
	moves = _reach(facts, squares, query)
	if not moves:
		return SpatialReport(title, "No matching legal moves for the requested filters.", ())
	destinations: dict[chess.Square, list[LegalDestination]] = {}
	for entry in moves:
		destinations.setdefault(entry.move.to_square, []).append(entry)
	count = len(destinations)
	totals = (
		f"{_side(facts.turn)} can reach {count} {'square' if count == 1 else 'squares'} "
		f"with {len(moves)} legal {'move' if len(moves) == 1 else 'moves'}."
	)
	if query.brief and query.square is None:
		return SpatialReport(title, totals, _move_lines(moves))
	ranked = sorted(destinations)
	groups = [
		f"{chess.square_name(square).upper()}: "
		f"{_spoken_list(_origin_text(entry) for entry in destinations[square])}."
		for square in ranked
	]
	return SpatialReport(
		title,
		" ".join((totals, *groups)),
		_move_lines(moves),
	)


def _report(
	board: chess.Board, facts: SpatialFacts, squares: frozenset[chess.Square],
	sides: tuple[chess.Color, ...], query: SpatialQuery, title: str, label: str,
) -> SpatialReport:
	match query.action:
		case "square" | "control" if query.square is not None:
			return _square_report(board, facts, query.square, sides, query, title)
		case "control":
			summary, matches = _control_feedback(board, facts, squares, sides, query, label)
			lines = tuple(_control_line(fact, sides) for fact in matches)
			filtered = bool(
				query.color or query.control or query.occupancy or query.piece_type is not None or query.regions
			)
			if not filtered:
				lines = (_distribution(facts, squares), *lines)
			return SpatialReport(title, summary, lines)
		case "access":
			return _access_report(facts, squares, query, title)
		case "region":
			if not query.regions or query.regions == ("quadrants",):
				names = QUADRANT_NAMES if query.regions else ("center", "extended-center", "queenside", "kingside")
				lines = tuple(f"{name.capitalize()}. {_region_summary(facts, resolve_region(board, (name,)), sides)}"
					for name in names)
				ranked = sorted(names, key=lambda name: -abs(_regional_difference(facts, resolve_region(board, (name,)))))
				findings = tuple(
					_region_feedback(facts, resolve_region(board, (name,)), sides, name, brief=True)
					for name in ranked[:1 if query.brief else 2]
				)
				details = tuple(
					line
					for name in names
					for line in (name.capitalize(), *_area_details(facts, resolve_region(board, (name,)), sides))
				) if query.details else lines
				return SpatialReport(title, " ".join(lines) if query.details else " ".join(findings), details)
			summary = f"{label.capitalize()}. {_region_summary(facts, squares, sides)} {_distribution(facts, squares)}"
			return SpatialReport(
				title, summary if query.details else _region_feedback(facts, squares, sides, label, brief=query.brief),
				(*_area_details(facts, squares, sides),
				 *(_control_line(facts.controls[square], sides) for square in sorted(squares))),
			)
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
				return SpatialReport(title, lines[0] if query.details else _space_feedback(board, facts, squares, sides, label, brief=query.brief), lines)
			comparisons = []
			for key, name in metric_names:
				difference = getattr(metrics[0], key) - getattr(metrics[1], key)
				if difference:
					side = chess.WHITE if difference > 0 else chess.BLACK
					comparisons.append(f"{_side(side)} has {abs(difference)} more {name}.")
			if query.details:
				return SpatialReport(title, " ".join(comparisons) or "Both sides have equal spatial measurements.", lines)
			return SpatialReport(title, _space_feedback(board, facts, squares, sides, label, brief=query.brief), lines)
		case "zones":
			return _zones(board, facts, sides, query, title)
		case _:
			raise ValueError(f"Unknown spatial family: {query.action}")


def _zone_span(squares: tuple[chess.Square, ...]) -> str:
	files = sorted({chess.square_file(square) for square in squares})
	ranks = sorted({chess.square_rank(square) for square in squares})
	first_file, last_file = chess.FILE_NAMES[files[0]], chess.FILE_NAMES[files[-1]]
	files_text = f"file {first_file}" if len(files) == 1 else f"files {first_file} to {last_file}"
	ranks_text = f"rank {ranks[0] + 1}" if len(ranks) == 1 else f"ranks {ranks[0] + 1} to {ranks[-1] + 1}"
	return f"across {files_text}, {ranks_text}"



def _zone_facts(
	board: chess.Board, facts: SpatialFacts, sides: tuple[chess.Color, ...], query: SpatialQuery,
) -> tuple[tuple[str, tuple], ...]:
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
	return tuple((category, control_zones_for(
		board, category, regions=query.regions, connectivity=connectivity,
		occupancy=query.occupancy, facts=facts,
	)) for category in categories)


def _zones(
	board: chess.Board, facts: SpatialFacts, sides: tuple[chess.Color, ...], query: SpatialQuery, title: str,
) -> SpatialReport:
	connectivity = query.connectivity or default_connectivity(board, query.regions)
	zone_reports = _zone_facts(board, facts, sides, query)
	summaries = []
	lines = []
	filtered = bool(query.color or query.control or query.occupancy or query.regions)
	for category, zones in zone_reports:
		label = category.capitalize()
		summaries.append(f"{label}: {len(zones)} zone{'s' if len(zones) != 1 else ''}.")
		if not zones:
			lines.append(f"{label}: no matching zones.")
		for number, zone in enumerate(zones, 1):
			where = ", ".join(zone.location_regions[:3])
			locations = where or _squares(zone.ordered_squares[:4])
			lines.append(f"{label} zone {number}. {zone.size} squares. Location: {locations}.")
			lines.extend(_area_details(facts, zone.squares, sides))
			lines.extend(_control_line(fact, sides) for fact in zone.square_controls)
	summary = " ".join(summaries)
	if query.brief or query.details:
		spoken = summary
	elif filtered:
		spoken = " ".join(
			f"{'Largest ' if index == 1 else ''}{category.lower()} zone {index}. {zone.size} squares. Location: "
			f"{', '.join(zone.location_regions[:3]) or _zone_span(zone.ordered_squares)}. "
			f"Includes {compress_squares_by_rank(zone.ordered_squares)}."
			for category, zones in zone_reports for index, zone in enumerate(zones, 1)
		) or "No matching control zones."
	else:
		largest = [f"{category.capitalize()}: {len(zones)} zones." for category, zones in zone_reports]
		largest.extend(
			f"Largest {category.lower()} zone: {zones[0].size} squares."
			for category, zones in zone_reports if zones
		)
		spoken = " ".join(largest) or "No matching control zones."
	return SpatialReport(title, spoken, (f"{connectivity.capitalize()} connectivity.", summary, *lines))
