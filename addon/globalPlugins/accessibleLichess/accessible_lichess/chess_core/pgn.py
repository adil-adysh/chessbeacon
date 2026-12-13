from __future__ import annotations

import re
from io import StringIO
from typing import TextIO

import chess
import chess.pgn

from .board import BoardState, MoveRecord, record_move


class InvalidPGNError(ValueError):
	"""Raised when PGN has no game or contains parser errors."""


_SAN_TOKEN = re.compile(r"(?:[KQRBN]?[a-h]?[1-8]?x?[a-h][1-8](?:=?[QRBN])?|O-O(?:-O)?|0-0(?:-0)?)(?:[+#])?(?:[!?]{1,2})?\Z")
_MOVE_NUMBER = re.compile(r"\d+\.(?:\.\.)?\Z")
_DEFAULT_HEADERS = {
	"Event": "?",
	"Site": "?",
	"Date": "????.??.??",
	"Round": "?",
	"White": "?",
	"Black": "?",
	"Result": "*",
}


def validate_movetext(text: str) -> None:
	"""Reject non-PGN garbage that python-chess's intentionally forgiving lexer skips.

	This is the single strict check for both single-game and collection ingestion; the
	vendored parser drops tokens that match no move pattern without recording an error.
	"""
	lines = [line for line in text.splitlines() if not line.lstrip().startswith("[")]
	body = "\n".join(lines)
	clean: list[str] = []
	i = 0
	while i < len(body):
		if body[i] == "{":
			end = body.find("}", i + 1)
			if end < 0:
				raise InvalidPGNError("PGN contains an unterminated comment")
			clean.append(" ")
			i = end + 1
		elif body[i] == ";" or body[i] == "%" and (i == 0 or body[i - 1] == "\n"):
			end = body.find("\n", i)
			i = len(body) if end < 0 else end
			clean.append(" ")
		else:
			clean.append(body[i])
			i += 1
	depth = 0
	for token in re.findall(r"\(|\)|[^\s()]+", "".join(clean)):
		attached_number = re.match(r"^\d+\.(?:\.\.)?([^.].*)$", token)
		if attached_number:
			token = attached_number.group(1)
		if token == "(":
			depth += 1
		elif token == ")":
			depth -= 1
			if depth < 0:
				raise InvalidPGNError("PGN has an unmatched variation close")
		elif token in {"*", "1-0", "0-1", "1/2-1/2"} or token.startswith("$") and token[1:].isdigit() or token in {"!", "?", "!!", "??", "!?", "?!", "e.p."} or _MOVE_NUMBER.fullmatch(token) or _SAN_TOKEN.fullmatch(token):
			continue
		else:
			raise InvalidPGNError(f"Invalid PGN token: {token}")
	if depth:
		raise InvalidPGNError("PGN has an unclosed variation")



def _parse_single_game(text: str) -> chess.pgn.Game:
	"""Parse exactly one game and reject a trailing second game."""
	stream = StringIO(text)
	game = chess.pgn.read_game(stream)
	if game is None:
		raise InvalidPGNError("PGN does not contain a game")
	if chess.pgn.read_game(stream) is not None:
		raise InvalidPGNError("PGN contains more than one game")
	return game


class PGNReview:
	def __init__(self, initial_board: chess.Board, moves: list[chess.Move], headers: dict[str, str]):
		self._initial_board = initial_board.copy(stack=False)
		self._board = initial_board.copy(stack=False)
		self._moves = moves
		self._headers = headers
		self._index = 0

	@classmethod
	def from_text(cls, text: str) -> PGNReview:
		return cls.from_stream(StringIO(text))

	@classmethod
	def from_stream(cls, stream: TextIO) -> PGNReview:
		text = stream.read()
		validate_movetext(text)
		return cls.from_game(_parse_single_game(text))

	@classmethod
	def from_game(cls, game: chess.pgn.Game) -> PGNReview:
		"""Build a review from an already-parsed game without serialising it again."""
		if game.errors:
			raise InvalidPGNError("PGN contains errors: " + "; ".join(str(error) for error in game.errors))
		moves = list(game.mainline_moves())
		if not moves and dict(game.headers) == _DEFAULT_HEADERS:
			raise InvalidPGNError("PGN does not contain a game")
		initial_board = game.board()
		if not initial_board.is_valid():
			raise InvalidPGNError("PGN starts from an invalid chess position")
		return cls(initial_board, moves, dict(game.headers))



	@property
	def headers(self) -> dict[str, str]:
		return dict(self._headers)

	@property
	def initial_fen(self) -> str:
		return self._initial_board.fen()

	@property
	def fen(self) -> str:
		return self._board.fen()

	@property
	def index(self) -> int:
		return self._index

	@property
	def move_count(self) -> int:
		return len(self._moves)

	@property
	def move_history(self) -> list[MoveRecord]:
		board = self._initial_board.copy(stack=False)
		history: list[MoveRecord] = []
		for move in self._moves:
			history.append(record_move(board, move))
			board.push(move)
		return history

	@property
	def board(self) -> BoardState:
		return BoardState(self._board)

	def board_at(self, ply: int) -> chess.Board:
		"""Return an independent mainline board at ``ply`` with its move stack intact."""
		if not isinstance(ply, int) or isinstance(ply, bool) or not 0 <= ply <= len(self._moves):
			raise ValueError(f"Ply must be between 0 and {len(self._moves)}")
		board = self._initial_board.copy(stack=False)
		for move in self._moves[:ply]:
			board.push(move)
		return board

	def fork(self) -> PGNReview:
		"""Return an independent navigation cursor over the same imported mainline."""
		review = PGNReview(self._initial_board, list(self._moves), dict(self._headers))
		review.seek(self._index)
		return review

	def next_move(self) -> MoveRecord | None:
		if self._index >= len(self._moves):
			return None
		move = self._moves[self._index]
		record = record_move(self._board, move)
		self._board.push(move)
		self._index += 1
		return record

	def previous_move(self) -> MoveRecord | None:
		if self._index == 0:
			return None
		move = self._board.pop()
		record = record_move(self._board, move)
		self._index -= 1
		return record

	def seek(self, ply: int) -> None:
		if not isinstance(ply, int) or isinstance(ply, bool) or not 0 <= ply <= len(self._moves):
			raise ValueError(f"Ply must be between 0 and {len(self._moves)}")
		self._board = self._initial_board.copy(stack=False)
		for move in self._moves[:ply]:
			self._board.push(move)
		self._index = ply
