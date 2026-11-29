import chess

from ..chess_core.board import BoardState, parse_square
from .models import Variation


class StaleVariationError(ValueError):
	"""Raised when a principal variation no longer matches the current position."""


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
