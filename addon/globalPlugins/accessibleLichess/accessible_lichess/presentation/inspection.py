"""Spoken descriptions for chess activity inspection."""

import chess

from ..chess_core.piece_activity import PieceActivity, inspect_piece


def _squares(squares):
	return ", ".join(chess.square_name(square) for square in squares) or "none"


def _mobility(activity: PieceActivity) -> str:
	if activity.legal_moves is None:
		return "legal mobility is available for the side to move"
	return f"{len(activity.legal_moves)} legal moves"


def _summary(activity: PieceActivity) -> str:
	points = activity.material
	material = "king has no material score" if points is None else f"{points} material point{'s' if points != 1 else ''}"
	return (
		f"{activity.name}, {material}, {_mobility(activity)}, "
		f"{len(activity.attackers)} attackers and {len(activity.defenders)} defenders"
		f"{', pinned' if activity.pinned else ''}."
	)


def describe_inspection(fen: str, action: str, squares: tuple[str, ...]) -> str:
	board = chess.Board(fen)
	if action in {"pieces", "weakpieces"}:
		activities = [inspect_piece(board, square) for square in sorted(board.piece_map())]
		exposed = [piece.name for piece in activities if piece.exposed]
		if action == "weakpieces":
			return "Potentially vulnerable, attacked and undefended. " + (", ".join(exposed) or "None.")
		return (
			f"{sum(piece.piece.color for piece in activities)} white pieces, "
			f"{sum(not piece.piece.color for piece in activities)} black pieces. "
			f"{sum(piece.pinned for piece in activities)} pinned, {len(exposed)} attacked and undefended."
		)
	pieces = tuple(
		inspect_piece(board, chess.parse_square(square), include_exchanges=action == "threats")
		for square in squares
	)
	piece = pieces[0]
	if action in {"value", "compare"}:
		return " ".join(_summary(item) for item in pieces)
	if action == "threats":
		captures = ", ".join(exchange.capture for exchange in piece.exchanges) or "none for the side to move"
		exchanges = " ".join(
			f"After {exchange.capture}, legal recaptures: {', '.join(exchange.recaptures) or 'none'}."
			for exchange in piece.exchanges
		)
		return (
			f"{piece.name}. Attacks from {_squares(piece.attackers)}. Defenders from {_squares(piece.defenders)}. "
			f"Legal captures against it, {captures}. {exchanges} {'Pinned.' if piece.pinned else ''}"
		).strip()
	moves = ", ".join(piece.legal_moves or ()) or "none"
	legal = f"Legal moves, {moves}" if piece.legal_moves is not None else _mobility(piece).capitalize()
	return (
		f"{piece.name}. {legal}. Geometric attacks from this piece, {_squares(piece.attacks)}. "
		f"{'Pinned.' if piece.pinned else ''}"
	).strip()
