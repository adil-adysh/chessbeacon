from __future__ import annotations

from io import StringIO
from typing import Any

import chess
import chess.pgn

from .models import Puzzle, PuzzleSource


class InvalidPuzzle(ValueError):
	"""Puzzle payload cannot be safely reconstructed or solved."""


def puzzle_from_payload(payload: Any, *, source: PuzzleSource = PuzzleSource.TRAINING) -> Puzzle:
	if not isinstance(payload, dict):
		raise InvalidPuzzle("Puzzle response must be an object")
	puzzle_data = payload.get("puzzle")
	game = payload.get("game", {})
	if not isinstance(puzzle_data, dict) or not isinstance(game, dict):
		raise InvalidPuzzle("Puzzle response is missing puzzle or game data")
	puzzle_id = puzzle_data.get("id")
	sequence = puzzle_data.get("solution")
	if not isinstance(puzzle_id, str) or not puzzle_id or not isinstance(sequence, list) or not sequence:
		raise InvalidPuzzle("Puzzle response is missing an ID or solution")
	if any(not isinstance(move, str) or len(move) not in (4, 5) for move in sequence):
		raise InvalidPuzzle("Puzzle solution contains an invalid UCI move")
	themes = puzzle_data.get("themes", ())
	if not isinstance(themes, (list, tuple)) or any(not isinstance(theme, str) for theme in themes):
		raise InvalidPuzzle("Puzzle themes are malformed")
	try:
		sequence = [chess.Move.from_uci(move).uci() for move in sequence]
	except ValueError as error:
		raise InvalidPuzzle("Puzzle solution contains an invalid UCI move") from error
	fen = puzzle_data.get("fen")
	initial_ply = puzzle_data.get("initialPly")
	if fen is None:
		pgn = game.get("pgn")
		if not isinstance(pgn, str) or not isinstance(initial_ply, int) or initial_ply < 0:
			raise InvalidPuzzle("Puzzle has no starting position or reconstructable game history")
		try:
			parsed = chess.pgn.read_game(StringIO(pgn))
			if parsed is None or parsed.errors:
				raise InvalidPuzzle("Puzzle game history is malformed")
			board = parsed.board()
			moves = tuple(parsed.mainline_moves())
			if len(moves) < initial_ply:
				raise InvalidPuzzle("Puzzle game history ends before its starting ply")
			for index, move in enumerate(moves):
				if index >= initial_ply:
					break
				board.push(move)
			fen = board.fen()
		except (ValueError, AssertionError) as error:
			raise InvalidPuzzle("Puzzle game history could not be reconstructed") from error
	if not isinstance(fen, str):
		raise InvalidPuzzle("Puzzle FEN is invalid")
	last_move = puzzle_data.get("lastMove")
	if last_move is not None:
		if not isinstance(last_move, str):
			raise InvalidPuzzle("Puzzle last move is invalid")
		try:
			last_move = chess.Move.from_uci(last_move).uci()
		except ValueError as error:
			raise InvalidPuzzle("Puzzle last move is invalid") from error
	try:
		board = chess.Board(fen)
		if not board.is_valid():
			raise ValueError("invalid chess position")
		for uci in sequence:
			move = chess.Move.from_uci(uci)
			if move not in board.legal_moves:
				raise ValueError("illegal solution move")
			board.push(move)
	except (ValueError, AssertionError) as error:
		raise InvalidPuzzle("Puzzle FEN or solution is invalid") from error
	return Puzzle(
		id=puzzle_id,
		game_id=game.get("id") if isinstance(game.get("id"), str) else None,
		fen=fen,
		solution=tuple(sequence),
		rating=puzzle_data.get("rating") if isinstance(puzzle_data.get("rating"), int) else None,
		rating_deviation=None,
		plays=puzzle_data.get("plays") if isinstance(puzzle_data.get("plays"), int) else None,
		themes=tuple(themes),
		initial_ply=initial_ply if isinstance(initial_ply, int) else None,
		last_move=last_move,
		game_pgn=game.get("pgn") if isinstance(game.get("pgn"), str) else None,
		mode=source,
	)
