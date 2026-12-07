"""Replay one engine or imported line into move facts from its exact root position."""

from __future__ import annotations

from collections.abc import Iterable

from .board import BoardState, MoveRecord, record_move, resolve_uci_move


def describe_uci_line(root_fen: str, uci_moves: Iterable[str]) -> tuple[MoveRecord, ...]:
	"""Return one ``MoveRecord`` per half-move, numbered and colored from ``root_fen``.

	The root position decides the first moving color and move number, so a line
	starting on Black or on move 25 is described correctly. An illegal move raises
	``ValueError`` naming the move instead of silently skipping it.
	"""
	board = BoardState(root_fen).board
	records: list[MoveRecord] = []
	for notation in uci_moves:
		move = resolve_uci_move(board, notation)
		records.append(record_move(board, move))
		board.push(move)
	return tuple(records)


def describe_san_move_at(board: BoardState, san: str) -> MoveRecord:
	"""Return the record for one SAN move played from ``board``."""
	return board.parse_san(san)
