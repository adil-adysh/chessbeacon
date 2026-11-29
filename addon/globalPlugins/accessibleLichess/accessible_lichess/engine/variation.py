import chess

from ..chess_core.board import BoardState, parse_square
from .models import Variation


class StaleVariationError(ValueError):
	"""Raised when a principal variation no longer matches the current position."""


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


class VariationNavigator:
	"""Navigates one or more PVs on temporary board copies."""

	def __init__(self, fen: str, variations: tuple[Variation, ...], position_id: str):
		if not variations:
			raise ValueError("At least one engine variation is required")
		self._snapshot = BoardState(fen).board
		self._variations = variations
		self._position_id = position_id
		self._selected_index = 0
		self._current_ply = 0

	@property
	def selected_variation(self) -> Variation:
		return self._variations[self._selected_index]

	@property
	def current_ply(self) -> int:
		return self._current_ply

	@property
	def current_move_san(self) -> str | None:
		if self._current_ply == 0:
			return None
		return self._san_moves[self._current_ply - 1]

	@property
	def board(self) -> chess.Board:
		board = self._snapshot.copy(stack=True)
		for uci in self.selected_variation.uci_moves[: self._current_ply]:
			board.push_uci(uci)
		return board

	@property
	def _san_moves(self) -> tuple[str, ...]:
		board = self._snapshot.copy(stack=True)
		san_moves = []
		for uci in self.selected_variation.uci_moves:
			move = chess.Move.from_uci(uci)
			if move not in board.legal_moves:
				raise ValueError(f"Principal variation contains an illegal move: {uci}")
			san_moves.append(board.san(move))
			board.push(move)
		return tuple(san_moves)

	def select_variation(self, rank: int) -> Variation:
		for index, variation in enumerate(self._variations):
			if variation.rank == rank:
				self._selected_index = index
				self._current_ply = 0
				return variation
		raise ValueError(f"No engine variation with rank {rank}")

	def move_forward(self) -> str | None:
		san_moves = self._san_moves
		if self._current_ply >= len(san_moves):
			return None
		move = san_moves[self._current_ply]
		self._current_ply += 1
		return move

	def move_backward(self) -> str | None:
		if self._current_ply == 0:
			return None
		move = self._san_moves[self._current_ply - 1]
		self._current_ply -= 1
		return move

	def square_description(self, coordinate: str) -> str:
		parse_square(coordinate)
		piece = BoardState(self.board).describe_square(coordinate).piece
		return f"{coordinate}: {piece or 'empty'}"

	def assert_current(self, current_position_id: str) -> None:
		if current_position_id != self._position_id:
			raise StaleVariationError("The board position changed; this engine variation is no longer available")
