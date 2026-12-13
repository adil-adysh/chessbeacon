from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace

import chess

from ..chess_core.board import BoardState, MoveRecord, record_move, resolve_uci_move
from ..engine.models import ExplorationLineResult, ExplorationResult, Variation

log = logging.getLogger(__name__)

EngineLine = Variation | ExplorationLineResult


class StaleEngineLineError(ValueError):
	"""Raised when a temporary line no longer belongs to the displayed source position."""


class EngineLineViewer:
	"""Owns temporary engine-line selection and board navigation without changing a game or branch."""

	def __init__(self, root_fen: str, lines: Sequence[EngineLine], source_position_id: str):
		if not source_position_id:
			raise ValueError("Source position identity must not be empty")
		self._root_board = BoardState(root_fen).board
		self._root_fen = self._root_board.fen()
		self._source_position_id = source_position_id
		self._lines: tuple[EngineLine, ...] = ()
		self._selected_index = 0
		self._pinned_line: EngineLine | None = None
		self._current_ply = 0
		self._revision = 0
		self.replace_lines(self._root_fen, lines, source_position_id)

	@property
	def root_fen(self) -> str:
		return self._root_fen

	@property
	def source_position_id(self) -> str:
		return self._source_position_id

	@property
	def position_id(self) -> str:
		"""Compatibility alias used by the prior `VariationNavigator` API."""
		return self._source_position_id

	@property
	def lines(self) -> tuple[EngineLine, ...]:
		return self._lines

	@property
	def selected_line(self) -> EngineLine:
		return self._pinned_line or self._lines[self._selected_index]

	@property
	def selected_rank(self) -> int:
		return self._line_rank(self.selected_line)

	@property
	def selected_variation(self) -> EngineLine:
		"""Compatibility alias; the selected value may also be an exploration line."""
		return self.selected_line

	@property
	def current_ply(self) -> int:
		return self._current_ply

	@property
	def revision(self) -> int:
		return self._revision

	@property
	def current_move_san(self) -> str | None:
		if self._current_ply == 0:
			return None
		return self._san_moves()[self._current_ply - 1]

	@property
	def current_move(self) -> MoveRecord | None:
		"""The move at the current preview ply, described from the exact root position."""
		if self._current_ply == 0:
			return None
		board = self._root_board.copy(stack=True)
		record: MoveRecord | None = None
		for uci in self.selected_line.uci_moves[: self._current_ply]:
			move = self._parse_legal_move(board, uci)
			record = record_move(board, move)
			board.push(move)
		return record

	@property
	def board(self) -> chess.Board:
		board = self._root_board.copy(stack=True)
		for uci in self.selected_line.uci_moves[: self._current_ply]:
			move = self._parse_legal_move(board, uci)
			board.push(move)
		return board

	@property
	def selected_san_moves(self) -> tuple[str, ...]:
		return self._san_moves()

	def replace_lines(
		self,
		root_fen: str,
		lines: Sequence[EngineLine],
		source_position_id: str,
	) -> None:
		if not source_position_id:
			raise ValueError("Source position identity must not be empty")
		new_lines = tuple(lines)
		if not new_lines:
			raise ValueError("At least one engine line is required")
		root_board = BoardState(root_fen).board
		root_fen = root_board.fen()
		preserve = source_position_id == self._source_position_id and root_fen == self._root_fen
		previous_line = self.selected_line if self._lines else None
		previous_ply = self._current_ply
		self._root_board = root_board
		self._root_fen = root_fen
		self._source_position_id = source_position_id
		self._lines = new_lines
		self._selected_index = 0
		self._pinned_line = None
		if preserve and previous_line is not None:
			previous_moves = previous_line.uci_moves
			matching_index = next(
				(index for index, line in enumerate(new_lines) if line.uci_moves == previous_moves),
				None,
			)
			if matching_index is None:
				matching_index = next(
					(
						index for index, line in enumerate(new_lines)
						if len(line.uci_moves) >= len(previous_moves)
						and line.uci_moves[:len(previous_moves)] == previous_moves
					),
					None,
				)
			if matching_index is not None:
				self._selected_index = matching_index
			elif previous_ply <= len(previous_moves):
				# Keep following the exact line the user opened even if it no longer
				# appears in the engine's latest ranked candidate set.
				self._pinned_line = previous_line
		self._current_ply = min(previous_ply, len(self.selected_line.uci_moves)) if preserve else 0
		self._revision += 1

	def select_line(self, rank: int) -> EngineLine:
		if not isinstance(rank, int) or isinstance(rank, bool) or rank < 1:
			raise ValueError("Select a line that is available in the latest engine result")
		for index, line in enumerate(self._lines):
			if self._line_rank(line) == rank:
				self._pinned_line = None
				self._selected_index = index
				self._current_ply = 0
				self._revision += 1
				log.debug(
					"engine-line select: rank=%r lines=%d selected=%r moves=%d type=%s",
					rank,
					len(self._lines),
					self._line_rank(line),
					len(line.uci_moves),
					type(line).__name__,
				)
				return line
		raise ValueError(f"No engine line with rank {rank}")

	def select_variation(self, rank: int) -> EngineLine:
		"""Compatibility alias used by existing board dialogs."""
		return self.select_line(rank)

	def move_forward(self) -> str | None:
		uci_moves = self.selected_line.uci_moves
		if self._current_ply >= len(uci_moves):
			return None
		board = self.board
		move = self._parse_legal_move(board, uci_moves[self._current_ply])
		san = board.san(move)
		self._current_ply += 1
		self._revision += 1
		return san

	def move_backward(self) -> str | None:
		if self._current_ply == 0:
			return None
		move = self._san_moves()[self._current_ply - 1]
		self._current_ply -= 1
		self._revision += 1
		return move

	def return_to_root(self) -> bool:
		if self._current_ply == 0:
			return False
		self._current_ply = 0
		self._revision += 1
		return True

	def square_description(self, coordinate: str) -> str:
		piece = BoardState(self.board).describe_square(coordinate).piece
		return f"{coordinate}: {piece or 'empty'}"

	def assert_current(self, current_position_id: str) -> None:
		if current_position_id != self._source_position_id:
			raise StaleEngineLineError("The board position changed; this engine line is no longer available")

	def _san_moves(self) -> tuple[str, ...]:
		board = self._root_board.copy(stack=True)
		sans = []
		for uci in self.selected_line.uci_moves:
			move = self._parse_legal_move(board, uci)
			sans.append(board.san(move))
			board.push(move)
		return tuple(sans)

	@staticmethod
	def _line_rank(line: EngineLine) -> int:
		if isinstance(line, Variation):
			return line.rank
		return line.rank_path[0] if line.rank_path else 0

	@staticmethod
	def _parse_legal_move(board: chess.Board, uci: str) -> chess.Move:
		try:
			return resolve_uci_move(board, uci)
		except ValueError as error:
			raise ValueError(f"Engine line contains an illegal move: {uci}") from error


@dataclass(frozen=True)
class PreviewCursor:
	"""A stable exploration origin tied to a particular displayed line and ply."""

	viewer: EngineLineViewer
	line: EngineLine
	ply: int
	revision: int

	@classmethod
	def capture(cls, viewer: EngineLineViewer) -> PreviewCursor:
		return cls(viewer, viewer.selected_line, viewer.current_ply, viewer.revision)

	def is_current(self, viewer: EngineLineViewer | None) -> bool:
		return viewer is not None and viewer is self.viewer and viewer.revision == self.revision

	def attach_continuation(self, result: ExplorationResult) -> ExplorationResult:
		"""Keep the preview rooted at the same source and preserve the followed prefix."""
		decisions = (
			tuple(decision for decision in self.line.decisions if decision.ply <= self.ply)
			if isinstance(self.line, ExplorationLineResult) else ()
		)
		lines = tuple(
			replace(
				line,
				uci_moves=self.line.uci_moves[:self.ply] + line.uci_moves,
				san_moves=self.line.san_moves[:self.ply] + line.san_moves,
				decisions=decisions + tuple(
					replace(decision, ply=decision.ply + self.ply) for decision in line.decisions
				),
			)
			for line in result.lines
		)
		return replace(result, lines=lines, requested_plies=result.requested_plies + self.ply)
