from __future__ import annotations

from dataclasses import replace
from enum import Enum

import chess

from .models import Puzzle, PuzzleAttempt, PuzzleTrainingMode


class PuzzleState(str, Enum):
	SOLVING = "solving"
	SOLVED = "solved"
	REVEALED = "revealed"
	CLOSED = "closed"


class PuzzleSession:
	"""Local authoritative attempt state; network and UI lifecycles stay outside."""

	def __init__(self, puzzle: Puzzle, mode: PuzzleTrainingMode = PuzzleTrainingMode.INDEPENDENT):
		self.puzzle = puzzle
		self.mode = mode
		self.board = chess.Board(puzzle.fen)
		self._solution_index = 0
		self._failed = False
		self._assisted = False
		self._completed = False
		self._incorrect_moves: list[tuple[str, str]] = []
		self._solution_review_cursor: int | None = None
		self.last_move_correct: bool | None = None
		self.submission_state = "notSubmitted"
		self._original_attempt: PuzzleAttempt | None = None
		self.state = PuzzleState.SOLVING

	@property
	def position_fen(self) -> str:
		return self.board.fen()

	@property
	def solving_color(self) -> chess.Color:
		return self.board.turn

	@property
	def solution_progress(self) -> int:
		return self._solution_index

	@property
	def attempt(self) -> PuzzleAttempt:
		return PuzzleAttempt(
			self.puzzle.id,
			self.mode,
			self._assisted,
			self._failed,
			self._completed,
			self.submission_state,
		)

	@property
	def original_attempt(self) -> PuzzleAttempt | None:
		"""Independent attempt facts retained when this session is retried as practice."""
		return self._original_attempt

	def set_submission_state(self, state: str) -> None:
		if self.mode is PuzzleTrainingMode.INDEPENDENT:
			self.submission_state = state
		elif self._original_attempt is not None:
			self._original_attempt = replace(self._original_attempt, submission_state=state)

	@property
	def incorrect_moves(self) -> tuple[tuple[str, str], ...]:
		"""Return legal rejected moves as (position FEN, UCI) review branches."""
		return tuple(self._incorrect_moves)

	@property
	def solution_review_cursor(self) -> int | None:
		return self._solution_review_cursor

	def play(self, uci: str) -> tuple[str, ...]:
		if self.state is not PuzzleState.SOLVING:
			raise RuntimeError("Puzzle is not accepting moves")
		try:
			move = chess.Move.from_uci(uci)
		except ValueError as error:
			raise ValueError("Invalid UCI move") from error
		if move not in self.board.legal_moves:
			raise ValueError("Illegal chess move")
		position_fen = self.board.fen()
		alternative_mate = False
		expected = chess.Move.from_uci(self.puzzle.solution[self._solution_index])
		if len(self.puzzle.solution) == 1 and move != expected:
			candidate = self.board.copy()
			candidate.push(move)
			alternative_mate = candidate.is_checkmate()
		if move != expected and not alternative_mate:
			self._failed = True
			self.last_move_correct = False
			self._incorrect_moves.append((position_fen, move.uci()))
			return ()
		self.last_move_correct = True
		self.board.push(move)
		self._solution_index += 1
		replies: list[str] = []
		while self._solution_index < len(self.puzzle.solution):
			opponent = chess.Move.from_uci(self.puzzle.solution[self._solution_index])
			if opponent not in self.board.legal_moves:
				raise RuntimeError("Validated puzzle solution no longer matches the board")
			self.board.push(opponent)
			replies.append(opponent.uci())
			self._solution_index += 1
			if self._solution_index >= len(self.puzzle.solution):
				break
			# Solution alternates; after a forced opponent move, return control to the solver.
			break
		if self._solution_index >= len(self.puzzle.solution):
			self._completed = True
			self.state = PuzzleState.SOLVED
		return tuple(replies)

	def mark_assisted(self) -> None:
		if self.state is not PuzzleState.SOLVING:
			raise RuntimeError("Assistance is only available while solving")
		if self.mode is PuzzleTrainingMode.INDEPENDENT and self._original_attempt is None:
			self._original_attempt = self.attempt
		self._assisted = True
		self.mode = PuzzleTrainingMode.PRACTICE
		self.submission_state = "notSubmitted"

	def reveal_solution(self) -> tuple[str, ...]:
		if self.state is PuzzleState.SOLVING:
			self.mark_assisted()
		elif self.state is PuzzleState.CLOSED:
			raise RuntimeError("Puzzle session is closed")
		self.state = PuzzleState.REVEALED
		self.board = chess.Board(self.puzzle.fen)
		self._solution_index = 0
		self._solution_review_cursor = 0
		return self.puzzle.solution

	def move_solution_review(self, delta: int) -> str | None:
		"""Move one ply through the revealed solution without reopening move submission."""
		if self.state is not PuzzleState.REVEALED or self._solution_review_cursor is None:
			raise RuntimeError("Solution review is not active")
		if delta not in (-1, 1):
			raise ValueError("Solution review moves by one ply at a time")
		if delta > 0:
			if self._solution_review_cursor >= len(self.puzzle.solution):
				return None
			uci = self.puzzle.solution[self._solution_review_cursor]
			move = chess.Move.from_uci(uci)
			if move not in self.board.legal_moves:
				raise RuntimeError("Validated puzzle solution no longer matches the review board")
			self.board.push(move)
			self._solution_review_cursor += 1
			return uci
		if self._solution_review_cursor <= 0:
			return None
		move = self.board.pop()
		self._solution_review_cursor -= 1
		return move.uci()

	def jump_solution_review(self, *, end: bool) -> None:
		"""Jump to the initial or final position of the revealed solution."""
		if self.state is not PuzzleState.REVEALED or self._solution_review_cursor is None:
			raise RuntimeError("Solution review is not active")
		target = len(self.puzzle.solution) if end else 0
		while self._solution_review_cursor < target:
			self.move_solution_review(1)
		while self._solution_review_cursor > target:
			self.move_solution_review(-1)

	def retry_as_practice(self) -> None:
		"""Restart this puzzle locally without creating another rated outcome."""
		if self.state is PuzzleState.CLOSED:
			raise RuntimeError("Puzzle session is closed")
		if self.mode is PuzzleTrainingMode.INDEPENDENT and self._original_attempt is None:
			self._original_attempt = self.attempt
		self.mode = PuzzleTrainingMode.PRACTICE
		self.board = chess.Board(self.puzzle.fen)
		self._solution_index = 0
		self._solution_review_cursor = None
		self._failed = False
		self._assisted = False
		self._completed = False
		self.submission_state = "notSubmitted"
		self.last_move_correct = None
		self.state = PuzzleState.SOLVING

	def close(self) -> None:
		self.state = PuzzleState.CLOSED
