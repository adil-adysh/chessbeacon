"""Build a PGN review with the official puzzle line and legal failed attempts."""

from __future__ import annotations

from io import StringIO

import chess
import chess.pgn

from .models import Puzzle


def build_puzzle_review_pgn(
	puzzle: Puzzle,
	incorrect_moves: tuple[tuple[str, str], ...] = (),
) -> str:
	"""Render a puzzle position as a reviewable PGN variation tree."""
	board = chess.Board(puzzle.fen)
	if not board.is_valid():
		raise ValueError("Puzzle position is invalid")
	game = chess.pgn.Game()
	game.setup(board)
	game.headers["Event"] = "Lichess puzzle review"
	game.headers["PuzzleId"] = puzzle.id
	if puzzle.rating is not None:
		game.headers["PuzzleRating"] = str(puzzle.rating)
	if puzzle.themes:
		game.headers["PuzzleThemes"] = ",".join(puzzle.themes)
	mainline_nodes = {board.fen(): game}
	node = game
	for uci in puzzle.solution:
		move = chess.Move.from_uci(uci)
		if move not in board.legal_moves:
			raise ValueError("Puzzle solution is illegal from the supplied position")
		node = node.add_main_variation(move)
		board.push(move)
		mainline_nodes[board.fen()] = node

	for position_fen, uci in incorrect_moves:
		node = mainline_nodes.get(position_fen)
		if node is None:
			continue
		position = chess.Board(position_fen)
		move = chess.Move.from_uci(uci)
		if not position.is_valid() or move not in position.legal_moves:
			continue
		if any(variation.move == move for variation in node.variations):
			continue
		branch = node.add_variation(move)
		branch.comment = "Attempted move"

	stream = StringIO()
	print(game, file=stream, end="\n")
	return stream.getvalue()
