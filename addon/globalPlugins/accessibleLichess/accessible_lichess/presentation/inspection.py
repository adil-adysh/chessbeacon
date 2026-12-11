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
	RayReach,
	SquareControl,
	WhatIfDiff,
)
from .spatial import inspect_spatial

__all__ = [
	"INSPECTION_FORMATTERS",
	"describe_inspection",
	"inspect_position",
	"register_inspection_formatter",
]

InspectionFormatter = Callable[[PositionFacts, InspectionQuery], InspectionResult]

_UNCONTROLLED_VIEWER_THRESHOLD = 12


def _squares(squares) -> str:
	return ", ".join(chess.square_name(square) for square in squares) or "none"


def _color_name(color: chess.Color) -> str:
	return "white" if color == chess.WHITE else "black"


def _piece_label(piece: chess.Piece | None) -> str:
	if piece is None:
		return "empty"
	return f"{_color_name(piece.color)} {chess.piece_name(piece.piece_type)}"


def _named_piece_on(square: chess.Square, piece: chess.Piece) -> str:
	return f"{_color_name(piece.color).capitalize()} {chess.piece_name(piece.piece_type)} on {chess.square_name(square)}"


def _format_controllers(controllers: tuple[ControllerInfo, ...]) -> str:
	if not controllers:
		return "none"
	parts = []
	for ctrl in controllers:
		label = f"{chess.piece_name(ctrl.piece.piece_type)} on {chess.square_name(ctrl.square)}"
		if ctrl.pinned:
			label += " (pinned)"
		parts.append(label)
	return ", ".join(parts)


def _format_state_changes(changes: tuple[PieceStateChange, ...]) -> str:
	return ", ".join(_named_piece_on(item.square, item.piece) for item in changes) or "none"


def _format_rays(rays: tuple[RayReach, ...], *, subject_label: str | None = None) -> str:
	if not rays:
		return ""
	parts = []
	for ray in rays:
		if ray.piece is not None:
			owner = _named_piece_on(ray.square, ray.piece)
		elif subject_label is not None:
			owner = subject_label
		else:
			owner = chess.square_name(ray.square)
		if ray.blocked_by is not None:
			blocker_sq, blocker = ray.blocked_by
			reach = (
				f"reaches {chess.square_name(ray.open_squares[-1])} then "
				if ray.open_squares
				else ""
			)
			parts.append(
				f"{owner} {ray.direction}: {reach}blocked at {chess.square_name(blocker_sq)} by {_piece_label(blocker)}"
			)
		elif ray.open_squares:
			parts.append(
				f"{owner} {ray.direction}: clear through {chess.square_name(ray.open_squares[-1])}"
			)
	return "; ".join(parts)


def _compress_squares_by_rank(squares: tuple[chess.Square, ...]) -> str:
	if not squares:
		return "none"
	by_rank: dict[int, list[int]] = {}
	for sq in squares:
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
		rank_parts.append(f"rank {rank_idx + 1}: {', '.join(ranges)}")
	return "; ".join(rank_parts)


def _format_file_range(start_file: int, end_file: int, rank_num: int) -> str:
	start_name = f"{chess.FILE_NAMES[start_file]}{rank_num}"
	if start_file == end_file:
		return start_name
	end_name = f"{chess.FILE_NAMES[end_file]}{rank_num}"
	return f"{start_name}-{end_name}"


def _mobility(activity: PieceActivity) -> str:
	if activity.legal_moves is None:
		return "legal mobility is available for the side to move"
	count = len(activity.legal_moves)
	return f"{count} legal move{'s' if count != 1 else ''}"


def _summary(activity: PieceActivity) -> str:
	points = activity.material
	material = "king has no material score" if points is None else f"{points} material point{'s' if points != 1 else ''}"
	return (
		f"{activity.name}, {material}, {_mobility(activity)}, "
		f"{len(activity.attackers)} attackers and {len(activity.defenders)} defenders"
		f"{', pinned' if activity.pinned else ''}."
	)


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
		f"Attackers: {_format_controllers(attacker_infos)}",
		f"Defenders: {_format_controllers(defender_infos)}",
		f"Geometric attacks: {_squares(activity.attacks)}",
	]
	if activity.legal_moves is not None:
		lines.append(f"Legal moves ({len(activity.legal_moves)}): {', '.join(activity.legal_moves) or 'none'}")
	else:
		lines.append(f"Legal moves: not {_color_name(activity.piece.color)}'s turn ({_color_name(facts.turn)} to move)")
	return lines


def _format_value_or_compare(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	activities = tuple(
		facts.piece_activity(square, include_legal_moves=True)
		for square in query.squares
	)
	summary = " ".join(_summary(item) for item in activities)
	sections = ["\n".join(_piece_detail_lines(facts, item)) for item in activities]
	title = "Piece comparison" if query.action == "compare" else f"Piece value: {chess.square_name(query.squares[0])}"
	return InspectionResult(summary=summary, details="\n\n".join(sections), title=title)


def _format_pieces(facts: PositionFacts, _query: InspectionQuery) -> InspectionResult:
	activities = facts.all_piece_activities(include_legal_moves=False)
	exposed = [piece for piece in activities if piece.exposed]
	pinned = [piece for piece in activities if piece.pinned]
	white = [piece for piece in activities if piece.piece.color == chess.WHITE]
	black = [piece for piece in activities if piece.piece.color == chess.BLACK]
	summary = (
		f"{len(white)} white pieces, {len(black)} black pieces. "
		f"{len(pinned)} pinned, {len(exposed)} attacked and undefended."
	)
	details = "\n\n".join((
		"White pieces:\n" + ("\n".join(p.name for p in white) or "None"),
		"Black pieces:\n" + ("\n".join(p.name for p in black) or "None"),
		"Pinned pieces:\n" + ("\n".join(p.name for p in pinned) or "None"),
		"Attacked and undefended:\n" + ("\n".join(p.name for p in exposed) or "None"),
	))
	return InspectionResult(summary=summary, details=details, title="Pieces overview")


def _format_weakpieces(facts: PositionFacts, _query: InspectionQuery) -> InspectionResult:
	activities = facts.all_piece_activities(include_legal_moves=False)
	exposed = [piece for piece in activities if piece.exposed]
	pinned = [piece for piece in activities if piece.pinned and piece.piece.piece_type != chess.KING]
	if not exposed:
		summary = "Potentially vulnerable, attacked and undefended. None."
	else:
		items = []
		for piece in exposed:
			note = f"attacked from {_squares(piece.attackers)}"
			if piece.pinned:
				note += ", pinned"
			items.append(f"{piece.name} ({note})")
		summary = (
			f"Potentially vulnerable, attacked and undefended ({len(exposed)}). "
			+ "; ".join(items) + "."
		)
	detail_lines = [f"Exposed (attacked and undefended, excluding kings): {len(exposed)}"]
	for piece in exposed:
		attackers = _format_controllers(facts.controllers_for_squares(piece.attackers))
		pin_note = " [pinned]" if piece.pinned else ""
		detail_lines.append(f"- {piece.name}{pin_note}: attacked by {attackers}")
	if pinned:
		detail_lines.append("")
		detail_lines.append(f"Pinned non-king pieces: {len(pinned)}")
		for piece in pinned:
			detail_lines.append(f"- {piece.name}")
	return InspectionResult(summary=summary, details="\n".join(detail_lines), title="Weak pieces")


def _format_threats(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	square = query.squares[0]
	square_name = chess.square_name(square)
	piece = facts.piece_activity(square, include_exchanges=True, include_legal_moves=False)
	attackers = facts.controllers_for_squares(piece.attackers)
	defenders = facts.controllers_for_squares(piece.defenders)
	pinned_attackers = [ctrl.square for ctrl in attackers if ctrl.pinned]

	if piece.piece.color == facts.turn:
		capture_text = f"No immediate legal captures ({_color_name(facts.turn)} to move)."
		exchange_text = ""
	else:
		captures = ", ".join(exchange.capture for exchange in piece.exchanges) or "none for the side to move"
		capture_text = f"Legal captures against it, {captures}."
		exchange_text = " ".join(
			f"After {exchange.capture}, legal recaptures: {', '.join(exchange.recaptures) or 'none'}."
			for exchange in piece.exchanges
		)

	extras: list[str] = []
	if pinned_attackers:
		extras.append(f"Pinned geometric attackers: {_squares(pinned_attackers)}.")
	if piece.exposed:
		extras.append("Undefended.")
	if piece.pinned:
		extras.append("Pinned.")

	summary_parts = [
		f"{piece.name}.",
		f"Attacks from {_squares(piece.attackers)}.",
		f"Defenders from {_squares(piece.defenders)}.",
		capture_text,
	]
	if exchange_text:
		summary_parts.append(exchange_text)
	summary_parts.extend(extras)
	summary = " ".join(summary_parts).strip()

	detail_lines = [
		piece.name,
		f"Turn: {_color_name(facts.turn)} to move",
		f"Pinned: {'yes' if piece.pinned else 'no'}",
		f"Undefended and attacked: {'yes' if piece.exposed else 'no'}",
		f"Geometric attackers: {_format_controllers(attackers)}",
		f"Geometric defenders: {_format_controllers(defenders)}",
	]
	if piece.piece.color == facts.turn:
		detail_lines.append(f"Legal captures against it: none immediately ({_color_name(facts.turn)} to move)")
	elif piece.exchanges:
		detail_lines.append("Legal captures and immediate recaptures:")
		for exchange in piece.exchanges:
			recaps = ", ".join(exchange.recaptures) or "none"
			detail_lines.append(f"- {exchange.capture} -> recaptures: {recaps}")
	else:
		detail_lines.append("Legal captures against it: none for the side to move")
	return InspectionResult(summary=summary, details="\n".join(detail_lines), title=f"Threats on {square_name}")


def _format_mobility(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	square = query.squares[0]
	square_name = chess.square_name(square)
	piece = facts.piece_activity(square, include_legal_moves=True)
	if piece.legal_moves is not None:
		count = len(piece.legal_moves)
		moves_text = ", ".join(piece.legal_moves) or "none"
		legal = f"{count} legal move{'s' if count != 1 else ''}: {moves_text}"
	else:
		piece_color = _color_name(piece.piece.color)
		legal = f"Not {piece_color}'s turn ({_color_name(facts.turn)} to move)"
	summary = (
		f"{piece.name}. {legal}. Geometric attacks from this piece, {_squares(piece.attacks)}. "
		f"{'Pinned.' if piece.pinned else ''}"
	).strip()
	details = "\n".join(_piece_detail_lines(facts, piece))
	return InspectionResult(summary=summary, details=details, title=f"Mobility of {square_name}")


def _format_control(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	square = query.squares[0]
	square_name = chess.square_name(square)
	ctrl = facts.square_control(square)
	w_count = len(ctrl.white_controllers)
	b_count = len(ctrl.black_controllers)
	header = f"{square_name}, {_piece_label(ctrl.occupant)}."
	if w_count == 0 and b_count == 0:
		summary = f"{header} Uncontrolled by either side."
	else:
		summary = (
			f"{header} White controls ({w_count}): {_format_controllers(ctrl.white_controllers)}. "
			f"Black controls ({b_count}): {_format_controllers(ctrl.black_controllers)}."
		)
	detail_lines = [
		f"Square: {square_name} ({_piece_label(ctrl.occupant)})",
		f"White controllers ({w_count}): {_format_controllers(ctrl.white_controllers)}",
		f"Black controllers ({b_count}): {_format_controllers(ctrl.black_controllers)}",
	]
	return InspectionResult(summary=summary, details="\n".join(detail_lines), title=f"Control of {square_name}")


def _format_access(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	square = query.squares[0]
	square_name = chess.square_name(square)
	acc = facts.square_access(square)
	turn_name = _color_name(acc.turn)
	opp_name = _color_name(not acc.turn)
	count = len(acc.legal_moves)
	parts = [f"{square_name}, {_piece_label(acc.occupant)}.", f"{turn_name.capitalize()} to move."]
	if count:
		parts.append(
			f"{count} legal move{'s' if count != 1 else ''} to {square_name}: {', '.join(acc.legal_moves)}."
		)
		if acc.en_passant_moves:
			parts.append("Includes en passant.")
	else:
		parts.append(f"No legal moves for {turn_name} to {square_name}.")
	if acc.restricted_attackers:
		parts.append(
			f"Restricted {turn_name} geometric attackers: {_format_controllers(acc.restricted_attackers)}."
		)
	if acc.opponent_controllers:
		parts.append(
			f"{opp_name.capitalize()} geometric control: {_format_controllers(acc.opponent_controllers)}."
		)
	summary = " ".join(parts)

	detail_lines = [
		f"Square: {square_name} ({_piece_label(acc.occupant)})",
		f"Real turn: {turn_name} to move",
		f"Legal moves to {square_name} ({count}): {', '.join(acc.legal_moves) or 'none'}",
		f"Legal captures: {', '.join(acc.legal_captures) or 'none'}",
		f"Legal quiet or push moves: {', '.join(acc.legal_non_captures) or 'none'}",
		f"En passant moves: {', '.join(acc.en_passant_moves) or 'none'}",
		f"Promotions: {', '.join(acc.promotions) or 'none'}",
		f"Restricted {turn_name} geometric attackers: {_format_controllers(acc.restricted_attackers)}",
		f"{opp_name.capitalize()} geometric control (turn not flipped): {_format_controllers(acc.opponent_controllers)}",
	]
	return InspectionResult(summary=summary, details="\n".join(detail_lines), title=f"Access to {square_name}")


def _format_uncontrolled(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	color = query.color
	label = "either side" if color is None else _color_name(color)
	unc = facts.uncontrolled_squares(color)
	count = len(unc.squares)
	large = count > _UNCONTROLLED_VIEWER_THRESHOLD
	if count == 0:
		summary = f"No squares uncontrolled by {label}."
	elif not large:
		summary = f"{count} square{'s' if count != 1 else ''} uncontrolled by {label}: {_squares(unc.squares)}."
	else:
		summary = f"{count} squares uncontrolled by {label}. {_compress_squares_by_rank(unc.squares)}."

	detail_lines = [f"{count} square{'s' if count != 1 else ''} uncontrolled by {label}."]
	if count:
		by_rank: dict[int, list[str]] = {}
		for sq in unc.squares:
			piece = facts.piece_at(sq)
			item = chess.square_name(sq)
			if piece is not None:
				item += f" ({_piece_label(piece)})"
			by_rank.setdefault(chess.square_rank(sq) + 1, []).append(item)
		for rank_num in sorted(by_rank):
			detail_lines.append(f"Rank {rank_num}: {', '.join(by_rank[rank_num])}")
	return InspectionResult(
		summary=summary,
		details="\n".join(detail_lines),
		title=f"Uncontrolled squares ({label})",
		open_viewer=large,
	)


def _format_line_control_summary(controls: tuple[SquareControl, ...]) -> tuple[str, list[str]]:
	white_sq = [ctrl.square for ctrl in controls if ctrl.white_controllers]
	black_sq = [ctrl.square for ctrl in controls if ctrl.black_controllers]
	uncontrolled_sq = [ctrl.square for ctrl in controls if not ctrl.white_controllers and not ctrl.black_controllers]
	summary = (
		f"Control: white controls {len(white_sq)} square{'s' if len(white_sq) != 1 else ''} ({_squares(white_sq)}), "
		f"black controls {len(black_sq)} square{'s' if len(black_sq) != 1 else ''} ({_squares(black_sq)})"
	)
	if uncontrolled_sq:
		summary += f", uncontrolled ({len(uncontrolled_sq)}): {_squares(uncontrolled_sq)}"
	summary += "."
	detail_lines = [
		f"White controls ({len(white_sq)}): {_squares(white_sq)}",
		f"Black controls ({len(black_sq)}): {_squares(black_sq)}",
		f"Uncontrolled ({len(uncontrolled_sq)}): {_squares(uncontrolled_sq)}",
	]
	return summary, detail_lines


def _format_line_summary_and_details(
	line: LineInspection,
	heading: str,
	*,
	turn: chess.Color,
	slider_noun: str,
) -> tuple[str, str]:
	occ_map = dict(line.occupants)
	occ_text = ", ".join(f"{chess.square_name(sq)} {_piece_label(p)}" for sq, p in line.occupants) or "empty"
	rays_text = _format_rays(line.rays)
	parts = [f"{heading}, {line.file_status.value}." if line.file_status is not None else f"{heading}."]
	parts.append(f"Pieces: {occ_text}.")
	control_details: list[str] = []
	if line.square_controls:
		control_summary, control_details = _format_line_control_summary(line.square_controls)
		parts.append(control_summary)
	if rays_text:
		parts.append(f"Geometric rays: {rays_text}.")
	if line.has_turn_slider:
		legal_text = ", ".join(line.legal_slider_moves) or "none"
		parts.append(f"Legal same-{line.kind} {slider_noun} moves ({_color_name(turn)} to move): {legal_text}.")
	summary = " ".join(parts)

	detail_lines = [heading]
	if line.file_status is not None:
		detail_lines.append(f"Status: {line.file_status.value}")
	detail_lines.append(f"White pawns: {_squares(line.white_pawns)}")
	detail_lines.append(f"Black pawns: {_squares(line.black_pawns)}")
	detail_lines.extend(control_details)
	ctrl_by_square = {ctrl.square: ctrl for ctrl in line.square_controls}
	detail_lines.append("Squares:")
	for sq in line.squares:
		line_item = f"- {chess.square_name(sq)}: {_piece_label(occ_map.get(sq))}"
		ctrl = ctrl_by_square.get(sq)
		if ctrl is not None:
			line_item += (
				f" | white: {_format_controllers(ctrl.white_controllers)}"
				f" | black: {_format_controllers(ctrl.black_controllers)}"
			)
		detail_lines.append(line_item)
	if rays_text:
		detail_lines.append(f"Geometric rays: {rays_text}")
	if line.has_turn_slider:
		legal_text = ", ".join(line.legal_slider_moves) or "none"
		detail_lines.append(f"Legal same-{line.kind} {slider_noun} moves ({_color_name(turn)} to move): {legal_text}")
	return summary, "\n".join(detail_lines)


def _format_files(facts: PositionFacts, _query: InspectionQuery) -> InspectionResult:
	overview = facts.files_overview()
	grouped: dict[FileStatus, list[str]] = {status: [] for status in FileStatus}
	major_notes: list[str] = []
	detail_lines: list[str] = ["Files overview (a through h):"]
	for line in overview.files:
		assert line.file_status is not None
		grouped[line.file_status].append(line.label)
		if line.file_status in {FileStatus.OPEN, FileStatus.HALF_OPEN_WHITE, FileStatus.HALF_OPEN_BLACK}:
			majors = [
				_named_piece_on(sq, piece)
				for sq, piece in line.occupants
				if piece.piece_type in {chess.ROOK, chess.QUEEN}
			]
			if majors:
				major_notes.append(f"file {line.label}: {', '.join(majors)}")
		occ = ", ".join(f"{chess.square_name(sq)} {_piece_label(p)}" for sq, p in line.occupants) or "empty"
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
	if major_notes:
		summary_parts.append("Major pieces on open or half-open files: " + "; ".join(major_notes) + ".")
	return InspectionResult(summary=" ".join(summary_parts), details="\n".join(detail_lines), title="Files overview")


def _format_file(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	assert query.file_index is not None
	line = facts.inspect_file(query.file_index)
	summary, details = _format_line_summary_and_details(
		line, f"File {line.label}", turn=facts.turn, slider_noun="rook/queen",
	)
	return InspectionResult(summary=summary, details=details, title=f"File {line.label}")


def _format_rank(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	assert query.rank_index is not None
	line = facts.inspect_rank(query.rank_index, is_zero_based=True)
	summary, details = _format_line_summary_and_details(
		line, f"Rank {line.label}", turn=facts.turn, slider_noun="rook/queen",
	)
	return InspectionResult(summary=summary, details=details, title=f"Rank {line.label}")


def _format_diagonal(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	square = query.squares[0]
	square_name = chess.square_name(square)
	diag = facts.inspect_diagonal(square)
	summary_parts = [f"{square_name} ({diag.square_color} square), {_piece_label(diag.occupant)}."]
	detail_blocks = [f"Square: {square_name} ({diag.square_color} square, {_piece_label(diag.occupant)})"]
	for entry in diag.diagonals:
		line_summary, line_details = _format_line_summary_and_details(
			entry.line, f"Diagonal {entry.span}", turn=facts.turn, slider_noun="bishop/queen",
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
	)


def _format_whatif(facts: PositionFacts, query: InspectionQuery) -> InspectionResult:
	assert query.move is not None
	return _present_whatif(facts.whatif(query.move))


def _present_whatif(diff: WhatIfDiff) -> InspectionResult:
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
		if gained or lost:
			gained_text = _squares(gained) if len(gained) <= 6 else f"{len(gained)} squares"
			lost_text = _squares(lost) if len(lost) <= 6 else f"{len(lost)} squares"
			control_bits.append(f"{side_label} control gained {gained_text}, lost {lost_text}")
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
		pins = ", ".join(_named_piece_on(p.square, p.piece) for p in diff.pins_created)
		defensive_bits.append(f"Pins created: {pins}.")
	if diff.pins_resolved:
		pins = ", ".join(_named_piece_on(p.square, p.piece) for p in diff.pins_resolved)
		defensive_bits.append(f"Pins resolved: {pins}.")
	parts.extend(defensive_bits)

	line_bits: list[str] = []
	for fc in diff.file_changes:
		line_bits.append(f"File {fc.file_letter} changes from {fc.before.value} to {fc.after.value}.")
	for rc in diff.slider_ray_changes:
		owner = _named_piece_on(rc.square, rc.piece)
		if rc.gained:
			line_bits.append(f"{owner} gains ray squares {_squares(rc.gained)}.")
		if rc.lost:
			line_bits.append(f"{owner} loses ray squares {_squares(rc.lost)}.")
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
		f"- White gained ({len(diff.white_gained_control)}): {_squares(diff.white_gained_control)}",
		f"- White lost ({len(diff.white_lost_control)}): {_squares(diff.white_lost_control)}",
		f"- Black gained ({len(diff.black_gained_control)}): {_squares(diff.black_gained_control)}",
		f"- Black lost ({len(diff.black_lost_control)}): {_squares(diff.black_lost_control)}",
		"",
		"Defensive and pin changes:",
		f"- Mover newly defended: {_format_state_changes(diff.mover_newly_defended)}",
		f"- Mover became undefended: {_format_state_changes(diff.mover_became_undefended)}",
		f"- Mover exposed: {_format_state_changes(diff.mover_became_exposed)}",
		f"- Mover no longer exposed: {_format_state_changes(diff.mover_no_longer_exposed)}",
		f"- Opponent newly attacked: {_format_state_changes(diff.opponent_newly_attacked)}",
		f"- Opponent lost defense: {_format_state_changes(diff.opponent_lost_defense)}",
		f"- Pins created: {', '.join(_named_piece_on(p.square, p.piece) for p in diff.pins_created) or 'none'}",
		f"- Pins resolved: {', '.join(_named_piece_on(p.square, p.piece) for p in diff.pins_resolved) or 'none'}",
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
