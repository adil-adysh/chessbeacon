"""Spoken summaries and optional detailed reports for deterministic chess inspection."""

from __future__ import annotations

from collections.abc import Callable

import chess

from ..application.inspection_spec import InspectionQuery, InspectionResult, build_inspection_query
from ..application.spatial_dsl import SpatialQuery
from ..chess_core.piece_activity import PieceActivity
from ..chess_core.position_facts import (
	ControllerInfo,
	FileStatus,
	LineInspection,
	PieceStateChange,
	PositionFacts,
	SquareControl,
	WhatIfDiff,
	square_color_name,
)
from .inspection_language import (
	color_name,
	compress_squares_by_rank,
	format_control_status,
	format_controllers,
	format_count,
	format_empty_result,
	format_piece,
	format_piece_list,
	format_piece_type,
	format_ray_reach,
	format_relationship,
	format_square_list,
	format_square_set,
	format_unavailable,
)
from .spatial import inspect_spatial

__all__ = [
	"INSPECTION_FORMATTERS",
	"describe_inspection",
	"inspect_position",
	"register_inspection_formatter",
]

InspectionFormatter = Callable[[PositionFacts, InspectionQuery], InspectionResult]

_RANK_FILE_SLIDERS = frozenset({chess.ROOK, chess.QUEEN})
_DIAGONAL_SLIDERS = frozenset({chess.BISHOP, chess.QUEEN})


def _sentence_case(text: str) -> str:
	return f"{text[0].upper()}{text[1:]}" if text else ""


def _format_state_changes(changes: tuple[PieceStateChange, ...]) -> str:
	return format_piece_list([(item.square, item.piece) for item in changes])


def _format_rays(rays, *, subject_label: str | None = None) -> str:
	if not rays:
		return ""
	return "; ".join(format_ray_reach(ray, subject_label=subject_label) for ray in rays)


def _format_mobility_clause(facts: PositionFacts, activity: PieceActivity) -> str:
	if activity.legal_moves is None:
		return format_unavailable(
			f"{color_name(activity.piece.color, capitalized=True)}'s legal mobility",
			f"{color_name(facts.turn)} to move",
		).rstrip(".")
	count = len(activity.legal_moves)
	if count == 0:
		return "no legal moves"
	return f"{format_count(count, 'legal move')}: {', '.join(activity.legal_moves)}"


def _piece_summary(facts: PositionFacts, activity: PieceActivity) -> str:
	attackers = facts.controllers_for_squares(activity.attackers)
	defenders = facts.controllers_for_squares(activity.defenders)
	points = activity.material
	material = (
		"king has no material score"
		if points is None
		else format_count(points, "material point")
	)
	mobility = _format_mobility_clause(facts, activity)
	attacks = (
		f"geometrically attacks {format_square_set(activity.attacks, compress_above=8)}"
		if activity.attacks
		else "no geometric attacks"
	)
	att_text = format_relationship("attacked by", attackers, empty_text="not attacked")
	def_text = format_relationship("defended by", defenders, empty_text="undefended")
	pin_text = ", pinned" if activity.pinned else ""
	return f"{activity.name}, {material}, {mobility}, {attacks}, {att_text}, {def_text}{pin_text}."


def _piece_detail_lines(
	facts: PositionFacts,
	activity: PieceActivity,
	*,
	attackers: tuple[ControllerInfo, ...] | None = None,
	defenders: tuple[ControllerInfo, ...] | None = None,
) -> list[str]:
	attacker_infos = attackers if attackers is not None else facts.controllers_for_squares(activity.attackers)
	defender_infos = defenders if defenders is not None else facts.controllers_for_squares(activity.defenders)
	lines = [
		activity.name,
		f"Material: {activity.material if activity.material is not None else 'king'}",
		f"Pinned: {'yes' if activity.pinned else 'no'}",
		f"Attackers ({len(attacker_infos)}): {format_controllers(attacker_infos, include_color=True)}",
		f"Defenders ({len(defender_infos)}): {format_controllers(defender_infos, include_color=True)}",
		f"Geometric attacks ({len(activity.attacks)}): {format_square_set(activity.attacks, compress_above=12)}",
	]
	if activity.legal_moves is not None:
		lines.append(f"Legal moves ({len(activity.legal_moves)}): {', '.join(activity.legal_moves) or 'none'}")
	else:
		lines.append(
			f"Legal moves: unavailable ({color_name(facts.turn)} to move; "
			f"piece is {color_name(activity.piece.color)})"
		)
	return lines


def _compare_overview(facts: PositionFacts, first: PieceActivity, second: PieceActivity) -> tuple[str, list[str]]:
	diffs: list[str] = []
	if first.material is not None and second.material is not None:
		delta = first.material - second.material
		if delta > 0:
			diffs.append(
				f"{first.name} has {format_count(delta, 'more material point')} than "
				f"{second.name} ({first.material} vs {second.material})."
			)
		elif delta < 0:
			diffs.append(
				f"{second.name} has {format_count(-delta, 'more material point')} than "
				f"{first.name} ({second.material} vs {first.material})."
			)
		else:
			diffs.append(f"Equal material ({format_count(first.material, 'point')} each).")
	else:
		diffs.append("Material comparison excludes the king.")

	att_delta = len(first.attacks) - len(second.attacks)
	if att_delta > 0:
		diffs.append(
			f"{first.name} geometrically attacks {format_count(att_delta, 'more square')} "
			f"({len(first.attacks)} vs {len(second.attacks)})."
		)
	elif att_delta < 0:
		diffs.append(
			f"{second.name} geometrically attacks {format_count(-att_delta, 'more square')} "
			f"({len(second.attacks)} vs {len(first.attacks)})."
		)
	else:
		diffs.append(f"Equal geometric reach ({format_count(len(first.attacks), 'square')} each).")

	if first.legal_moves is not None and second.legal_moves is not None:
		mob_delta = len(first.legal_moves) - len(second.legal_moves)
		if mob_delta > 0:
			diffs.append(
				f"{first.name} has {format_count(mob_delta, 'more legal move')} "
				f"({len(first.legal_moves)} vs {len(second.legal_moves)})."
			)
		elif mob_delta < 0:
			diffs.append(
				f"{second.name} has {format_count(-mob_delta, 'more legal move')} "
				f"({len(second.legal_moves)} vs {len(first.legal_moves)})."
			)
		else:
			diffs.append(f"Equal legal mobility ({format_count(len(first.legal_moves), 'move')} each).")
	else:
		diffs.append(
			f"Legal mobility comparison is unavailable ({color_name(facts.turn)} to move)."
		)

	if first.pinned != second.pinned:
		pinned_piece = first if first.pinned else second
		unpinned_piece = second if first.pinned else first
		diffs.append(f"{pinned_piece.name} is pinned while {unpinned_piece.name} is not.")
	if first.exposed != second.exposed:
		exposed_piece = first if first.exposed else second
		safe_piece = second if first.exposed else first
		diffs.append(f"{exposed_piece.name} is attacked and undefended while {safe_piece.name} is not.")

	return " ".join(diffs), diffs


def _format_value_or_compare(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	activities = tuple(
		facts.piece_activity(square, include_legal_moves=True)
		for square in query.squares
	)
	sections = ["\n".join(_piece_detail_lines(facts, item)) for item in activities]
	if query.action == "compare":
		comparison_summary, comparison_lines = _compare_overview(facts, activities[0], activities[1])
		summary = f"{comparison_summary} {_piece_summary(facts, activities[0])} {_piece_summary(facts, activities[1])}"
		details = "\n\n".join(["Comparison:\n" + "\n".join(comparison_lines), *sections])
		title = "Piece comparison"
	else:
		summary = _piece_summary(facts, activities[0])
		details = "\n\n".join(sections)
		title = f"Piece value: {chess.square_name(query.squares[0])}"
	return InspectionResult(
		summary=summary,
		details=details,
		title=title,
		open_viewer=query.details,
	)


def _format_pieces(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	activities = facts.all_piece_activities(include_legal_moves=False)
	exposed = [piece for piece in activities if piece.exposed]
	pinned = [piece for piece in activities if piece.pinned]
	white = [piece for piece in activities if piece.piece.color == chess.WHITE]
	black = [piece for piece in activities if piece.piece.color == chess.BLACK]
	white_list = format_piece_list([(p.square, p.piece) for p in white], include_color=False, capitalized=False)
	black_list = format_piece_list([(p.square, p.piece) for p in black], include_color=False, capitalized=False)
	pinned_text = (
		f"{len(pinned)} pinned ({format_piece_list([(p.square, p.piece) for p in pinned])})"
		if pinned
		else "0 pinned"
	)
	exposed_text = (
		f"{len(exposed)} attacked and undefended ({format_piece_list([(p.square, p.piece) for p in exposed])})"
		if exposed
		else "0 attacked and undefended"
	)
	summary = (
		f"{format_count(len(white), 'white piece')}, {format_count(len(black), 'black piece')}. "
		f"White: {white_list}. Black: {black_list}. "
		f"{pinned_text}, {exposed_text}."
	)
	exposed_details = []
	for p in exposed:
		attackers = facts.controllers_for_squares(p.attackers)
		exposed_details.append(f"{p.name} ({format_relationship('attacked by', attackers)})")
	details = "\n\n".join((
		"White pieces:\n" + ("\n".join(p.name for p in white) or "None"),
		"Black pieces:\n" + ("\n".join(p.name for p in black) or "None"),
		"Pinned pieces:\n" + ("\n".join(p.name for p in pinned) or "None"),
		"Attacked and undefended:\n" + ("\n".join(exposed_details) or "None"),
	))
	return InspectionResult(
		summary=summary,
		details=details,
		title="Pieces overview",
		open_viewer=query.details,
	)


def _format_weakpieces(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	activities = facts.all_piece_activities(include_legal_moves=False)
	exposed = [piece for piece in activities if piece.exposed]
	pinned = [piece for piece in activities if piece.pinned and piece.piece.piece_type != chess.KING]
	pinned_only = [piece for piece in pinned if not piece.exposed]

	summary_parts: list[str] = []
	if exposed:
		exposed_items = []
		for piece in exposed:
			attackers = facts.controllers_for_squares(piece.attackers)
			reasons = [format_relationship("attacked by", attackers), "undefended"]
			if piece.pinned:
				reasons.append("pinned")
			exposed_items.append(f"{piece.name} ({', '.join(reasons)})")
		summary_parts.append(
			f"{format_count(len(exposed), 'attacked and undefended piece')}: " + "; ".join(exposed_items) + "."
		)
	if pinned_only:
		pinned_items = []
		for piece in pinned_only:
			attackers = facts.controllers_for_squares(piece.attackers)
			defenders = facts.controllers_for_squares(piece.defenders)
			reasons = ["pinned"]
			if attackers:
				reasons.append(format_relationship("attacked by", attackers))
			if defenders:
				reasons.append(format_relationship("defended by", defenders))
			pinned_items.append(f"{piece.name} ({', '.join(reasons)})")
		summary_parts.append(
			f"{format_count(len(pinned_only), 'other pinned piece')}: " + "; ".join(pinned_items) + "."
		)
	if not summary_parts:
		summary = format_empty_result("No vulnerable pieces: no non-king pieces are attacked and undefended or pinned.")
	else:
		summary = " ".join(summary_parts)

	detail_lines = [f"Exposed (attacked and undefended, excluding kings): {len(exposed)}"]
	for piece in exposed:
		attackers = facts.controllers_for_squares(piece.attackers)
		pin_note = " [pinned]" if piece.pinned else ""
		detail_lines.append(f"- {piece.name}{pin_note}: {format_relationship('attacked by', attackers)}, undefended")
	if pinned:
		detail_lines.append("")
		detail_lines.append(f"Pinned non-king pieces: {len(pinned)}")
		for piece in pinned:
			attackers = facts.controllers_for_squares(piece.attackers)
			defenders = facts.controllers_for_squares(piece.defenders)
			notes = [
				format_relationship("attacked by", attackers, empty_text="not attacked"),
				format_relationship("defended by", defenders, empty_text="undefended"),
			]
			detail_lines.append(f"- {piece.name}: {', '.join(notes)}")
	return InspectionResult(
		summary=summary,
		details="\n".join(detail_lines),
		title="Weak pieces",
		open_viewer=query.details,
	)


def _format_threats(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	square = query.squares[0]
	square_name = chess.square_name(square)
	piece = facts.piece_activity(square, include_exchanges=True, include_legal_moves=False)
	if piece.piece.piece_type == chess.KING:
		return _format_king_threats(facts, query, piece)
	attackers = facts.controllers_for_squares(piece.attackers)
	defenders = facts.controllers_for_squares(piece.defenders)

	if piece.piece.color == facts.turn:
		capture_text = f"No immediate legal captures ({color_name(facts.turn)} to move)."
		exchange_text = ""
	elif piece.exchanges:
		captures = ", ".join(exchange.capture for exchange in piece.exchanges)
		capture_text = f"Legal captures against it: {captures}."
		exchange_text = " ".join(
			f"After {exchange.capture}, legal recaptures: {', '.join(exchange.recaptures) or 'none'}."
			for exchange in piece.exchanges
		)
	else:
		capture_text = "Legal captures against it: none for the side to move."
		exchange_text = ""

	summary_parts = [
		f"{piece.name}.",
		f"{format_relationship('Attacked by', attackers, empty_text='Not attacked')}.",
		f"{format_relationship('Defended by', defenders, empty_text='Undefended')}.",
		capture_text,
	]
	if exchange_text:
		summary_parts.append(exchange_text)
	if piece.pinned:
		summary_parts.append("Pinned.")
	summary = " ".join(summary_parts).strip()

	detail_lines = [
		piece.name,
		f"Turn: {color_name(facts.turn)} to move",
		f"Pinned: {'yes' if piece.pinned else 'no'}",
		f"Undefended and attacked: {'yes' if piece.exposed else 'no'}",
		f"Geometric attackers ({len(attackers)}): {format_controllers(attackers, include_color=True)}",
		f"Geometric defenders ({len(defenders)}): {format_controllers(defenders, include_color=True)}",
	]
	if piece.piece.color == facts.turn:
		detail_lines.append(f"Legal captures against it: none immediately ({color_name(facts.turn)} to move)")
	elif piece.exchanges:
		detail_lines.append("Legal captures and immediate recaptures:")
		for exchange in piece.exchanges:
			recaps = ", ".join(exchange.recaptures) or "none"
			detail_lines.append(f"- {exchange.capture} -> recaptures: {recaps}")
	else:
		detail_lines.append("Legal captures against it: none for the side to move")
	return InspectionResult(
		summary=summary,
		details="\n".join(detail_lines),
		title=f"Threats on {square_name}",
		open_viewer=query.details,
	)


def _format_king_threats(facts: PositionFacts, query: InspectionQuery, piece: PieceActivity) -> InspectionResult:
	square = query.squares[0]
	king_color = piece.piece.color
	king_is_moving = king_color == facts.turn
	checkers = facts.checkers if king_is_moving and facts.in_check else ()
	controllers = checkers if checkers else facts.controllers(not king_color, square)
	destinations = facts.legal_king_destinations(square) if king_is_moving else None
	if facts.is_checkmate:
		status = "Checkmate."
	elif facts.is_stalemate:
		status = "Stalemate."
	elif checkers:
		status = (
			f"Double check by {format_controllers(checkers, include_color=True)}."
			if len(checkers) > 1
			else f"In check by {format_controllers(checkers, include_color=True)}."
		)
	elif king_is_moving:
		status = "Not in check."
	else:
		status = (
			f"Geometrically attacked by {format_controllers(controllers, include_color=True)}."
			if controllers
			else "Not geometrically attacked."
		)
	mobility = (
			f"{format_count(len(destinations), 'legal king move')}."
			if destinations is not None
			else "King is not on move; legal mobility is not reported."
		)
	coordinate = chess.square_name(square).upper()
	color = "white" if king_color else "black"
	summary = f"{coordinate}, {color} king. {status} {mobility}"
	detail_lines = [
		f"{coordinate}, {color} king",
		f"Side to move: {'white' if facts.turn else 'black'}",
		f"Check status: {'checkmate' if facts.is_checkmate else 'stalemate' if facts.is_stalemate else 'in check' if checkers else 'not in check' if king_is_moving else 'not the side to move'}",
		f"Checking pieces ({len(checkers)}): {format_controllers(checkers, include_color=True)}",
		(f"Legal king destinations ({len(destinations)}): {', '.join(destinations) or 'none'}"
		 if destinations is not None else "Legal king destinations: not reported because this king is not on move"),
	]
	return InspectionResult(
		summary=summary,
		details="\n".join(detail_lines),
		title=f"King square {coordinate}",
		open_viewer=query.details,
	)


def _format_mobility(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	square = query.squares[0]
	square_name = chess.square_name(square)
	piece = facts.piece_activity(square, include_legal_moves=True)
	if piece.legal_moves is not None:
		count = len(piece.legal_moves)
		if count:
			legal = f"{format_count(count, 'legal move')}: {', '.join(piece.legal_moves)}."
		else:
			legal = "No legal moves."
	else:
		legal = format_unavailable(
			f"{color_name(piece.piece.color, capitalized=True)}'s legal mobility",
			f"{color_name(facts.turn)} to move",
		)
	attacks_text = (
		f"Geometric attacks ({len(piece.attacks)}): {format_square_set(piece.attacks, compress_above=8)}."
		if piece.attacks
		else "No geometric attacks."
	)
	restrictions: list[str] = []
	if piece.pinned:
		restrictions.append("Pinned.")
	elif piece.legal_moves is not None and not piece.legal_moves and piece.attacks:
		restrictions.append("All attacked squares are unavailable for legal moves.")
	summary = " ".join([f"{piece.name}.", legal, attacks_text, *restrictions]).strip()
	details = "\n".join(_piece_detail_lines(facts, piece))
	return InspectionResult(
		summary=summary,
		details=details,
		title=f"Mobility of {square_name}",
		open_viewer=query.details,
	)


def _format_control(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	square = query.squares[0]
	square_name = chess.square_name(square)
	ctrl = facts.square_control(square)
	w_count = len(ctrl.white_controllers)
	b_count = len(ctrl.black_controllers)
	status = format_control_status(w_count, b_count)
	header = f"{square_name}, {square_color_name(square)} square, {format_piece_type(ctrl.occupant)}."
	if w_count == 0 and b_count == 0:
		summary = f"{header} Uncontrolled. No pieces control {square_name}."
	else:
		white_text = (
			f"White controllers ({w_count}): {format_controllers(ctrl.white_controllers)}."
			if w_count
			else "White has no controllers."
		)
		black_text = (
			f"Black controllers ({b_count}): {format_controllers(ctrl.black_controllers)}."
			if b_count
			else "Black has no controllers."
		)
		summary = f"{header} {_sentence_case(status)}. {white_text} {black_text}"
	detail_lines = [
		f"Square: {square_name} ({square_color_name(square)} square, {format_piece_type(ctrl.occupant)})",
		f"Control: {status}",
		f"White controllers ({w_count}): {format_controllers(ctrl.white_controllers)}",
		f"Black controllers ({b_count}): {format_controllers(ctrl.black_controllers)}",
	]
	return InspectionResult(
		summary=summary,
		details="\n".join(detail_lines),
		title=f"Control of {square_name}",
		open_viewer=query.details,
	)


def _format_access(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	square = query.squares[0]
	square_name = chess.square_name(square)
	acc = facts.square_access(square)
	turn_name = color_name(acc.turn)
	opp_name = color_name(not acc.turn)
	count = len(acc.legal_moves)
	parts = [f"{square_name}, {format_piece_type(acc.occupant)}.", f"{turn_name.capitalize()} to move."]
	if count:
		parts.append(
			f"{format_count(count, 'legal move')} to 1 destination ({square_name}): {', '.join(acc.legal_moves)}."
		)
		if acc.en_passant_moves:
			parts.append("Includes en passant.")
	else:
		parts.append(f"No legal moves for {turn_name} to {square_name} (0 destinations).")
	if acc.restricted_attackers:
		parts.append(
			f"Restricted {turn_name} geometric attackers: {format_controllers(acc.restricted_attackers)}."
		)
	if acc.opponent_controllers:
		parts.append(
			f"{opp_name.capitalize()} geometric control (legal access unavailable; {turn_name} to move): "
			f"{format_controllers(acc.opponent_controllers)}."
		)
	summary = " ".join(parts)

	detail_lines = [
		f"Square: {square_name} ({format_piece_type(acc.occupant)})",
		f"Turn: {turn_name} to move",
		f"Legal moves to {square_name} ({count}): {', '.join(acc.legal_moves) or 'none'}",
		f"Legal captures: {', '.join(acc.legal_captures) or 'none'}",
		f"Legal quiet or push moves: {', '.join(acc.legal_non_captures) or 'none'}",
		f"En passant moves: {', '.join(acc.en_passant_moves) or 'none'}",
		f"Promotions: {', '.join(acc.promotions) or 'none'}",
		f"Restricted {turn_name} geometric attackers: {format_controllers(acc.restricted_attackers)}",
		f"{opp_name.capitalize()} geometric control (not {opp_name}'s turn): {format_controllers(acc.opponent_controllers)}",
	]
	return InspectionResult(
		summary=summary,
		details="\n".join(detail_lines),
		title=f"Access to {square_name}",
		open_viewer=query.details,
	)


def _format_uncontrolled(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	color = query.color
	label = "either side" if color is None else color_name(color)
	unc = facts.uncontrolled_squares(color)
	count = len(unc.squares)
	if count == 0:
		summary = format_empty_result(f"No squares uncontrolled by {label}.")
	elif count <= 12:
		summary = f"{format_count(count, 'square')} uncontrolled by {label}: {format_square_list(unc.squares)}."
	else:
		summary = f"{format_count(count, 'square')} uncontrolled by {label}. {compress_squares_by_rank(unc.squares)}."

	detail_lines = [f"{format_count(count, 'square')} uncontrolled by {label}."]
	if count:
		by_rank: dict[int, list[str]] = {}
		for sq in unc.squares:
			piece = facts.piece_at(sq)
			item = chess.square_name(sq)
			if piece is not None:
				item += f" ({format_piece_type(piece)})"
			by_rank.setdefault(chess.square_rank(sq) + 1, []).append(item)
		for rank_num in sorted(by_rank):
			detail_lines.append(f"Rank {rank_num}: {', '.join(by_rank[rank_num])}")
	return InspectionResult(
		summary=summary,
		details="\n".join(detail_lines),
		title=f"Uncontrolled squares ({label})",
		open_viewer=query.details,
	)


def _format_line_control_summary(controls: tuple[SquareControl, ...]) -> tuple[str, list[str]]:
	white_only = [ctrl.square for ctrl in controls if ctrl.white_controllers and not ctrl.black_controllers]
	black_only = [ctrl.square for ctrl in controls if ctrl.black_controllers and not ctrl.white_controllers]
	contested = [ctrl.square for ctrl in controls if ctrl.white_controllers and ctrl.black_controllers]
	uncontrolled = [ctrl.square for ctrl in controls if not ctrl.white_controllers and not ctrl.black_controllers]
	white_total = [ctrl.square for ctrl in controls if ctrl.white_controllers]
	black_total = [ctrl.square for ctrl in controls if ctrl.black_controllers]

	segments: list[str] = []
	if white_only:
		segments.append(
			f"controlled only by White ({len(white_only)}): {format_square_list(white_only)}"
		)
	if black_only:
		segments.append(
			f"controlled only by Black ({len(black_only)}): {format_square_list(black_only)}"
		)
	if contested:
		segments.append(f"contested ({len(contested)}): {format_square_list(contested)}")
	if uncontrolled:
		segments.append(f"uncontrolled ({len(uncontrolled)}): {format_square_list(uncontrolled)}")
	summary = "Control: " + ", ".join(segments) + "." if segments else "Control: none."

	detail_lines = [
		f"Controlled only by White ({len(white_only)}): {format_square_list(white_only)}",
		f"Controlled only by Black ({len(black_only)}): {format_square_list(black_only)}",
		f"Contested ({len(contested)}): {format_square_list(contested)}",
		f"Uncontrolled ({len(uncontrolled)}): {format_square_list(uncontrolled)}",
		f"White total control ({len(white_total)}): {format_square_list(white_total)}",
		f"Black total control ({len(black_total)}): {format_square_list(black_total)}",
	]
	return summary, detail_lines


def _same_line_legal_moves(facts: PositionFacts, squares: tuple[chess.Square, ...]) -> tuple[str, ...]:
	square_set = set(squares)
	matching = [move for move in facts.legal_moves if move.from_square in square_set and move.to_square in square_set]
	if not matching:
		return ()
	board = chess.Board(facts.fen)
	return tuple(board.san(move) for move in matching)


def _format_line_summary_and_details(
	facts: PositionFacts,
	line: LineInspection,
	heading: str,
	*,
	slider_noun: str,
	slider_types: frozenset[chess.PieceType],
) -> tuple[str, str]:
	turn = facts.turn
	occ_map = dict(line.occupants)
	occ_text = format_piece_list(line.occupants) if line.occupants else "empty"
	rays_text = _format_rays(line.rays)
	parts = [f"{heading}, {line.file_status.value}." if line.file_status is not None else f"{heading}."]
	parts.append(f"Pieces: {occ_text}.")

	controls = line.square_controls or tuple(facts.square_control(sq) for sq in line.squares)
	control_summary, control_details = _format_line_control_summary(controls)
	parts.append(control_summary)

	if rays_text:
		parts.append(f"Geometric rays: {rays_text}.")

	same_line_moves = _same_line_legal_moves(facts, line.squares)
	slider_move_set = set(line.legal_slider_moves)
	other_line_moves = tuple(move for move in same_line_moves if move not in slider_move_set)
	has_off_turn_slider = any(
		piece.color != turn and piece.piece_type in slider_types
		for _, piece in line.occupants
	)

	if line.has_turn_slider:
		legal_text = ", ".join(line.legal_slider_moves) or "none"
		parts.append(f"Legal same-{line.kind} {slider_noun} moves ({color_name(turn)} to move): {legal_text}.")
		if other_line_moves:
			parts.append(f"Other legal same-{line.kind} moves: {', '.join(other_line_moves)}.")
	elif same_line_moves:
		parts.append(f"Legal same-{line.kind} moves ({color_name(turn)} to move): {', '.join(same_line_moves)}.")
	else:
		parts.append(f"No legal same-{line.kind} moves ({color_name(turn)} to move).")
	if has_off_turn_slider:
		parts.append(
			format_unavailable(
				f"Opponent {slider_noun} legal moves along this {line.kind}",
				f"{color_name(turn)} to move",
			)
		)
	summary = " ".join(parts)

	detail_lines = [heading]
	if line.file_status is not None:
		detail_lines.append(f"Status: {line.file_status.value}")
	detail_lines.append(f"White pawns: {format_square_list(line.white_pawns)}")
	detail_lines.append(f"Black pawns: {format_square_list(line.black_pawns)}")
	detail_lines.extend(control_details)
	ctrl_by_square = {ctrl.square: ctrl for ctrl in controls}
	detail_lines.append("Squares:")
	for sq in line.squares:
		line_item = f"- {chess.square_name(sq)}: {format_piece_type(occ_map.get(sq))}"
		ctrl = ctrl_by_square.get(sq)
		if ctrl is not None:
			line_item += (
				f" | white: {format_controllers(ctrl.white_controllers)}"
				f" | black: {format_controllers(ctrl.black_controllers)}"
			)
		detail_lines.append(line_item)
	if rays_text:
		detail_lines.append(f"Geometric rays: {rays_text}")
	if line.has_turn_slider:
		legal_text = ", ".join(line.legal_slider_moves) or "none"
		detail_lines.append(f"Legal same-{line.kind} {slider_noun} moves ({color_name(turn)} to move): {legal_text}")
		if other_line_moves:
			detail_lines.append(f"Other legal same-{line.kind} moves: {', '.join(other_line_moves)}")
	else:
		detail_lines.append(
			f"Legal same-{line.kind} moves ({color_name(turn)} to move): {', '.join(same_line_moves) or 'none'}"
		)
	return summary, "\n".join(detail_lines)


def _format_files(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	overview = facts.files_overview()
	grouped: dict[FileStatus, list[str]] = {status: [] for status in FileStatus}
	relevant_occupancy: list[str] = []
	has_open_or_half_open = False
	detail_lines: list[str] = ["Files overview (a through h):"]
	for line in overview.files:
		assert line.file_status is not None
		grouped[line.file_status].append(line.label)
		if line.file_status in {FileStatus.OPEN, FileStatus.HALF_OPEN_WHITE, FileStatus.HALF_OPEN_BLACK}:
			has_open_or_half_open = True
			if line.occupants:
				relevant_occupancy.append(f"file {line.label}: {format_piece_list(line.occupants)}")
		occ = format_piece_list(line.occupants) if line.occupants else "empty"
		detail_lines.append(f"File {line.label} ({line.file_status.value}): {occ}")
		rays = _format_rays(line.rays)
		if rays:
			detail_lines.append(f"  Rays: {rays}")

	summary_parts = [
		f"Open files: {', '.join(grouped[FileStatus.OPEN]) or 'none'}.",
		f"Half-open for white: {', '.join(grouped[FileStatus.HALF_OPEN_WHITE]) or 'none'}.",
		f"Half-open for black: {', '.join(grouped[FileStatus.HALF_OPEN_BLACK]) or 'none'}.",
		f"Closed: {', '.join(grouped[FileStatus.CLOSED]) or 'none'}.",
	]
	if relevant_occupancy:
		summary_parts.append("Occupancy on open or half-open files: " + "; ".join(relevant_occupancy) + ".")
	elif has_open_or_half_open:
		summary_parts.append("Open and half-open files are empty.")
	return InspectionResult(
		summary=" ".join(summary_parts),
		details="\n".join(detail_lines),
		title="Files overview",
		open_viewer=query.details,
	)


def _format_file(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	assert query.file_index is not None
	line = facts.inspect_file(query.file_index)
	summary, details = _format_line_summary_and_details(
		facts,
		line,
		f"File {line.label}",
		slider_noun="rook/queen",
		slider_types=_RANK_FILE_SLIDERS,
	)
	return InspectionResult(
		summary=summary,
		details=details,
		title=f"File {line.label}",
		open_viewer=query.details,
	)


def _format_rank(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	assert query.rank_index is not None
	line = facts.inspect_rank(query.rank_index, is_zero_based=True)
	summary, details = _format_line_summary_and_details(
		facts,
		line,
		f"Rank {line.label}",
		slider_noun="rook/queen",
		slider_types=_RANK_FILE_SLIDERS,
	)
	return InspectionResult(
		summary=summary,
		details=details,
		title=f"Rank {line.label}",
		open_viewer=query.details,
	)


def _format_diagonal(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	square = query.squares[0]
	square_name = chess.square_name(square)
	diag = facts.inspect_diagonal(square)
	summary_parts = [f"{square_name} ({diag.square_color} square), {format_piece_type(diag.occupant)}."]
	detail_blocks = [f"Square: {square_name} ({diag.square_color} square, {format_piece_type(diag.occupant)})"]
	for entry in diag.diagonals:
		line_summary, line_details = _format_line_summary_and_details(
			facts,
			entry.line,
			f"Diagonal {entry.span}",
			slider_noun="bishop/queen",
			slider_types=_DIAGONAL_SLIDERS,
		)
		from_text = _format_rays(entry.from_square_rays, subject_label=f"From {square_name}")
		if from_text:
			summary_parts.append(f"{line_summary} From {square_name}: {from_text}.")
			line_details += f"\nFrom {square_name}: {from_text}"
		else:
			summary_parts.append(line_summary)
		detail_blocks.append(line_details)
	return InspectionResult(
		summary=" ".join(summary_parts),
		details="\n\n".join(detail_blocks),
		title=f"Diagonals through {square_name}",
		open_viewer=query.details,
	)


def _format_whatif(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	assert query.move is not None
	return _present_whatif(facts.whatif(query.move), open_viewer=query.details)


def _present_whatif(diff: WhatIfDiff, *, open_viewer: bool = False) -> InspectionResult:
	move = diff.move
	header = f"If {move.color} plays {move.san} ({move.moving_piece} from {move.from_square} to {move.to_square}):"
	parts = [header]
	if diff.check_resolved:
		parts.append("Resolves check.")
	if diff.checkmate:
		parts.append("Checkmate.")
	elif diff.stalemate:
		parts.append("Stalemate.")
	elif diff.check_given:
		parts.append("Gives check.")

	control_bits: list[str] = []
	for side_label, gained, lost in (
		("White", diff.white_gained_control, diff.white_lost_control),
		("Black", diff.black_gained_control, diff.black_lost_control),
	):
		if gained and lost:
			control_bits.append(
				f"{side_label} control gained {format_square_set(gained, compress_above=6)}, "
				f"lost {format_square_set(lost, compress_above=6)}"
			)
		elif gained:
			control_bits.append(f"{side_label} control gained {format_square_set(gained, compress_above=6)}")
		elif lost:
			control_bits.append(f"{side_label} control lost {format_square_set(lost, compress_above=6)}")
	parts.append((" ".join(f"{bit}." for bit in control_bits)) if control_bits else "No square control changes.")

	defensive_bits: list[str] = []
	if diff.mover_newly_defended:
		defensive_bits.append(f"Newly defended: {_format_state_changes(diff.mover_newly_defended)}.")
	if diff.mover_became_undefended:
		defensive_bits.append(f"Became undefended: {_format_state_changes(diff.mover_became_undefended)}.")
	if diff.mover_became_exposed:
		defensive_bits.append(f"Exposed: {_format_state_changes(diff.mover_became_exposed)}.")
	if diff.mover_no_longer_exposed:
		defensive_bits.append(f"No longer exposed: {_format_state_changes(diff.mover_no_longer_exposed)}.")
	if diff.opponent_newly_attacked:
		defensive_bits.append(f"Newly attacked opponent pieces: {_format_state_changes(diff.opponent_newly_attacked)}.")
	if diff.opponent_lost_defense:
		defensive_bits.append(f"Opponent lost defense on: {_format_state_changes(diff.opponent_lost_defense)}.")
	if diff.pins_created:
		pins = format_piece_list([(p.square, p.piece) for p in diff.pins_created])
		defensive_bits.append(f"Pins created: {pins}.")
	if diff.pins_resolved:
		pins = format_piece_list([(p.square, p.piece) for p in diff.pins_resolved])
		defensive_bits.append(f"Pins resolved: {pins}.")
	parts.extend(defensive_bits)

	line_bits: list[str] = []
	for fc in diff.file_changes:
		line_bits.append(f"File {fc.file_letter} changes from {fc.before.value} to {fc.after.value}.")
	for rc in diff.slider_ray_changes:
		owner = format_piece(rc.square, rc.piece)
		if rc.gained:
			line_bits.append(f"{owner} gains ray squares {format_square_set(rc.gained, compress_above=6)}.")
		if rc.lost:
			line_bits.append(f"{owner} loses ray squares {format_square_set(rc.lost, compress_above=6)}.")
	if line_bits:
		parts.extend(line_bits)

	detail_lines = [
		header,
		(
			f"Checkmate: {'yes' if diff.checkmate else 'no'}, Check: {'yes' if diff.check_given else 'no'}, "
			f"Stalemate: {'yes' if diff.stalemate else 'no'}, Resolves check: {'yes' if diff.check_resolved else 'no'}"
		),
		"",
		"Control changes:",
		f"- White gained ({len(diff.white_gained_control)}): {format_square_set(diff.white_gained_control, compress_above=12)}",
		f"- White lost ({len(diff.white_lost_control)}): {format_square_set(diff.white_lost_control, compress_above=12)}",
		f"- Black gained ({len(diff.black_gained_control)}): {format_square_set(diff.black_gained_control, compress_above=12)}",
		f"- Black lost ({len(diff.black_lost_control)}): {format_square_set(diff.black_lost_control, compress_above=12)}",
		"",
		"Defensive and pin changes:",
		f"- Mover newly defended: {_format_state_changes(diff.mover_newly_defended)}",
		f"- Mover became undefended: {_format_state_changes(diff.mover_became_undefended)}",
		f"- Mover exposed: {_format_state_changes(diff.mover_became_exposed)}",
		f"- Mover no longer exposed: {_format_state_changes(diff.mover_no_longer_exposed)}",
		f"- Opponent newly attacked: {_format_state_changes(diff.opponent_newly_attacked)}",
		f"- Opponent lost defense: {_format_state_changes(diff.opponent_lost_defense)}",
		f"- Pins created: {format_piece_list([(p.square, p.piece) for p in diff.pins_created])}",
		f"- Pins resolved: {format_piece_list([(p.square, p.piece) for p in diff.pins_resolved])}",
		"",
		"Line changes:",
	]
	if line_bits:
		detail_lines.extend(f"- {item}" for item in line_bits)
	else:
		detail_lines.append("- None")

	return InspectionResult(
		summary=" ".join(parts),
		details="\n".join(detail_lines),
		title=f"What if {move.san}",
		open_viewer=open_viewer,
	)


INSPECTION_FORMATTERS: dict[str, InspectionFormatter] = {
	"value": _format_value_or_compare,
	"compare": _format_value_or_compare,
	"pieces": _format_pieces,
	"weakpieces": _format_weakpieces,
	"threats": _format_threats,
	"mobility": _format_mobility,
	"control": _format_control,
	"access": _format_access,
	"uncontrolled": _format_uncontrolled,
	"files": _format_files,
	"file": _format_file,
	"rank": _format_rank,
	"diagonal": _format_diagonal,
	"whatif": _format_whatif,
}


def register_inspection_formatter(name: str, formatter: InspectionFormatter) -> None:
	"""Register a deterministic formatter for an inspection command name."""
	INSPECTION_FORMATTERS[name] = formatter


def inspect_position(
	fen: str,
	query_or_action: InspectionQuery | SpatialQuery | str,
	args: tuple[str, ...] = (),
) -> InspectionResult:
	"""Compute one deterministic board inspection result via explicit registry lookup."""
	if isinstance(query_or_action, SpatialQuery):
		return inspect_spatial(fen, query_or_action)
	query = (
		query_or_action
		if isinstance(query_or_action, InspectionQuery)
		else build_inspection_query(query_or_action, args)
	)
	formatter = INSPECTION_FORMATTERS.get(query.action)
	if formatter is None:
		raise ValueError(f"Unknown inspection action: {query.action}")
	return formatter(PositionFacts.from_fen(fen), query)


def describe_inspection(fen: str, action: str, squares: tuple[str, ...] = ()) -> str:
	"""Return only the concise spoken summary for a deterministic inspection query."""
	return inspect_position(fen, action, squares).summary
