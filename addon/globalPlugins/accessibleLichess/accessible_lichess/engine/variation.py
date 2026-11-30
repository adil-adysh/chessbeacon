import chess

from ..application.engine_line_viewer import (
	EngineLineViewer as VariationNavigator,
)
from ..application.engine_line_viewer import (
	StaleEngineLineError as StaleVariationError,
)
from ..chess_core.board import parse_square

__all__ = [
	"StaleVariationError",
	"VariationNavigator",
	"cycle_variation_piece",
	"legal_variation_moves",
	"move_variation_selection",
	"scan_variation_ray",
]


def move_variation_selection(
	coordinate: str,
	file_delta: int,
	rank_delta: int,
	*,
	white_at_bottom: bool,
) -> str:
	"""Move a temporary PV-board cursor without changing the game controller."""
	parse_square(coordinate)
	if not white_at_bottom:
		file_delta *= -1
		rank_delta *= -1
	file_index = min(7, max(0, ord(coordinate[0]) - ord("a") + file_delta))
	rank_index = min(7, max(0, int(coordinate[1]) - 1 + rank_delta))
	return f"{chr(ord('a') + file_index)}{rank_index + 1}"


def cycle_variation_piece(
	board: chess.Board,
	coordinate: str,
	piece_symbol: str,
	*,
	reverse: bool,
	white_at_bottom: bool,
) -> str | None:
	"""Find a piece on a PV board in the same order as normal board navigation."""
	parse_square(coordinate)
	if len(piece_symbol) != 1 or piece_symbol.lower() not in "kqrbnp":
		raise ValueError("Piece symbol must be one of k, q, r, b, n, or p")
	files = "abcdefgh" if white_at_bottom else "hgfedcba"
	ranks = "87654321" if white_at_bottom else "12345678"
	squares = [f"{file}{rank}" for rank in ranks for file in files]
	start = squares.index(coordinate)
	step = -1 if reverse else 1
	for offset in range(1, len(squares) + 1):
		candidate = squares[(start + step * offset) % len(squares)]
		piece = board.piece_at(chess.parse_square(candidate))
		if piece is not None and piece.symbol().lower() == piece_symbol.lower():
			return candidate
	return None


def scan_variation_ray(
	square: str,
	*,
	diagonal: bool,
	reverse: bool,
	white_at_bottom: bool,
) -> tuple[tuple[str, ...], ...]:
	"""Return board rays from a PV cursor using the current orientation."""
	parse_square(square)
	file_index = ord(square[0]) - ord("a")
	rank_index = int(square[1]) - 1
	directions = (
		[(1, 1), (1, -1), (-1, -1), (-1, 1)]
		if diagonal
		else [(0, 1), (1, 0), (0, -1), (-1, 0)]
	)
	if not white_at_bottom:
		directions = [(-file_delta, -rank_delta) for file_delta, rank_delta in directions]
	if reverse:
		directions.reverse()
	rays = []
	for file_delta, rank_delta in directions:
		ray = []
		file_pos, rank_pos = file_index + file_delta, rank_index + rank_delta
		while 0 <= file_pos < 8 and 0 <= rank_pos < 8:
			ray.append(f"{chr(ord('a') + file_pos)}{rank_pos + 1}")
			file_pos += file_delta
			rank_pos += rank_delta
		rays.append(tuple(ray))
	return tuple(rays)


def legal_variation_moves(board: chess.Board, square: str, *, captures_only: bool = False) -> tuple[str, ...]:
	"""List SAN moves from a selected square on a temporary PV board."""
	parse_square(square)
	moves = [
		move for move in board.legal_moves
		if move.from_square == chess.parse_square(square)
		and (not captures_only or board.is_capture(move))
	]
	return tuple(board.san(move) for move in moves)
