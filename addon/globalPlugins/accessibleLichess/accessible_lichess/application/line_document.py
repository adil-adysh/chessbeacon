"""The move list a workspace shows for the selected engine line, and the context it continues."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import chess

from ..engine.branch import AnalysisBranch


def _advance(fullmove: int, side: str, plies: int) -> tuple[int, str]:
	"""Return the fullmove number and side to move after `plies` half-moves."""
	white_to_move = side == "white"
	for _ in range(plies):
		if white_to_move:
			white_to_move = False
		else:
			white_to_move = True
			fullmove += 1
	return fullmove, "white" if white_to_move else "black"


def _validate(first_fullmove: int, first_side: str) -> None:
	if not isinstance(first_fullmove, int) or isinstance(first_fullmove, bool) or first_fullmove < 1:
		raise ValueError("Move numbering must start at a positive fullmove number")
	if first_side not in ("white", "black"):
		raise ValueError("Move numbering must start on white or black")


def _sans(moves: Iterable[str]) -> tuple[str, ...]:
	result = tuple(moves)
	if any(not isinstance(move, str) or not move for move in result):
		raise ValueError("Move lists must contain SAN text")
	return result


def number_moves(
	moves: Iterable[str],
	*,
	fullmove: int = 1,
	side: str = "white",
) -> tuple[MoveEntry, ...]:
	"""Assign each half-move its fullmove number and moving color."""
	_validate(fullmove, side)
	entries: list[MoveEntry] = []
	white_to_move = side == "white"
	current = fullmove
	for move in _sans(moves):
		entries.append(MoveEntry(current, "white" if white_to_move else "black", move))
		if white_to_move:
			white_to_move = False
		else:
			white_to_move = True
			current += 1
	return tuple(entries)


@dataclass(frozen=True)
class MoveEntry:
	"""One half-move with the two facts a reader needs: its number and its color."""

	fullmove: int
	color: str
	san: str

	def __post_init__(self) -> None:
		_validate(self.fullmove, self.color)


@dataclass(frozen=True)
class MoveSection:
	heading: str
	entries: tuple[MoveEntry, ...]

	def __post_init__(self) -> None:
		if not isinstance(self.heading, str) or not self.heading.strip():
			raise ValueError("A move section needs a heading")
		object.__setattr__(self, "entries", tuple(self.entries))


@dataclass(frozen=True)
class LineHistory:
	"""The moves already played before the selected line, with their starting numbering."""

	previous_moves: tuple[str, ...] = ()
	first_fullmove: int = 1
	first_side: str = "white"
	initial_fen: str | None = None

	def __post_init__(self) -> None:
		object.__setattr__(self, "previous_moves", _sans(self.previous_moves))
		_validate(self.first_fullmove, self.first_side)

	@classmethod
	def from_board(cls, board: chess.Board) -> LineHistory:
		"""Read the played moves from a board that carries its full move stack."""
		if not isinstance(board, chess.Board):
			raise TypeError("Line history must be read from a chess board")
		root = board.root()
		replay = root.copy(stack=False)
		sans: list[str] = []
		for move in board.move_stack:
			sans.append(replay.san(move))
			replay.push(move)
		return cls(tuple(sans), root.fullmove_number, "white" if root.turn else "black", root.fen())

	@classmethod
	def from_uci(cls, initial_fen: str, moves: Iterable[str]) -> LineHistory:
		"""Read the played moves from an initial position and validated UCI history."""
		board = chess.Board(initial_fen)
		root = board.copy(stack=False)
		sans: list[str] = []
		for notation in moves:
			move = board.parse_uci(notation)
			if move not in board.legal_moves:
				raise ValueError(f"Illegal UCI move: {notation}")
			sans.append(board.san(move))
			board.push(move)
		return cls(tuple(sans), root.fullmove_number, "white" if root.turn else "black", root.fen())

	def followed_by(self, line_moves: Iterable[str]) -> MoveDocument:
		return MoveDocument(
			self.previous_moves,
			_sans(line_moves),
			self.first_fullmove,
			self.first_side,
			self.initial_fen,
		)


def branch_line_history(branch: AnalysisBranch) -> LineHistory:
	"""Use the branch's own move path: its root is the position Analyze began from."""
	if not isinstance(branch, AnalysisBranch):
		raise TypeError("Line history must be read from an analysis branch")
	root = branch.root_board
	return LineHistory(
		tuple(node.san for node in branch.history if node.san),
		root.fullmove_number,
		"white" if root.turn else "black",
		root.fen(),
	)


@dataclass(frozen=True)
class MoveDocument:
	"""One readable move list: the moves before the line, and the line itself."""

	previous_moves: tuple[str, ...] = ()
	line_moves: tuple[str, ...] = ()
	first_fullmove: int = 1
	first_side: str = "white"
	initial_fen: str | None = None

	def __post_init__(self) -> None:
		object.__setattr__(self, "previous_moves", _sans(self.previous_moves))
		object.__setattr__(self, "line_moves", _sans(self.line_moves))
		_validate(self.first_fullmove, self.first_side)

	@property
	def sections(self) -> tuple[MoveSection, ...]:
		"""Heading and numbered entries; a line from the first move is a single section."""
		if self.previous_moves and not self.line_moves:
			return (MoveSection("Game moves", number_moves(
				self.previous_moves, fullmove=self.first_fullmove, side=self.first_side,
			)),)
		if not self.previous_moves:
			return (
				MoveSection(
					"Current line",
					number_moves(self.line_moves, fullmove=self.first_fullmove, side=self.first_side),
				),
			)
		fullmove, side = _advance(self.first_fullmove, self.first_side, len(self.previous_moves))
		return (
			MoveSection(
				"Previous moves",
				number_moves(self.previous_moves, fullmove=self.first_fullmove, side=self.first_side),
			),
			MoveSection("Current line", number_moves(self.line_moves, fullmove=fullmove, side=side)),
		)
