"""One notation contract shared by Play, Analyze and the legacy controller path."""

import chess
import globalPlugins.accessibleLichess  # noqa: F401 - adds the bundled chess package to sys.path
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import (
	resolve_move_notation,
	resolve_uci_move,
)
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.engine.branch import AnalysisBranch


def _branch(fen: str | None = None) -> AnalysisBranch:
	root_fen = chess.Board().fen() if fen is None else fen
	return AnalysisBranch("source", "position", root_fen)


@pytest.mark.parametrize(
	("notation", "uci"),
	[
		("e4", "e2e4"),
		("e2e4", "e2e4"),
		("E2E4", "e2e4"),
		("nf3", "g1f3"),
		("Nf3", "g1f3"),
		("  e4  ", "e2e4"),
	],
)
def test_start_position_notation_resolves_identically_everywhere(notation: str, uci: str) -> None:
	assert resolve_move_notation(chess.Board(), notation).uci() == uci
	assert _branch().push_notation(notation).uci == uci
	assert ChessController().play_notation(notation).uci == uci


@pytest.mark.parametrize(
	("fen", "notation", "uci"),
	[
		("4k3/8/8/8/8/8/8/4K2R w K - 0 1", "o-o", "e1g1"),
		("4k3/8/8/8/8/8/8/4K2R w K - 0 1", "O-O+", "e1g1"),
		("4k3/8/8/8/8/8/8/R3K3 w Q - 0 1", "o-o-o", "e1c1"),
		("4k3/8/8/8/8/8/8/R3K3 w Q - 0 1", "0-0-0#", "e1c1"),
	],
)
def test_castling_spellings_resolve_identically_everywhere(fen: str, notation: str, uci: str) -> None:
	assert resolve_move_notation(chess.Board(fen), notation).uci() == uci
	assert _branch(fen).push_notation(notation).uci == uci


@pytest.mark.parametrize("notation", ["--", "0000", "Z0", "@@@@"])
def test_null_move_spellings_are_rejected_by_every_entry_point(notation: str) -> None:
	with pytest.raises(ValueError, match="Null moves"):
		resolve_move_notation(chess.Board(), notation)
	with pytest.raises(ValueError):
		resolve_uci_move(chess.Board(), notation)
	with pytest.raises(ValueError, match="Null moves"):
		_branch().push_notation(notation)


@pytest.mark.parametrize("notation", ["nf9", "e2e5", "Qh9"])
def test_illegal_input_is_rejected_by_every_entry_point(notation: str) -> None:
	with pytest.raises(ValueError):
		resolve_move_notation(chess.Board(), notation)
	with pytest.raises(ValueError):
		_branch().push_notation(notation)
	with pytest.raises(ValueError):
		ChessController().play_notation(notation)


def test_ambiguous_input_is_rejected_identically_by_resolver_and_branch() -> None:
	fen = "4k3/8/3B4/8/8/r7/1P6/4K3 w - - 0 1"
	with pytest.raises(ValueError, match="Ambiguous move"):
		resolve_move_notation(chess.Board(fen), "bxa3")
	with pytest.raises(ValueError, match="Ambiguous move"):
		_branch(fen).push_notation("bxa3")


def test_resolve_uci_move_requires_legality_and_never_mutates_the_board() -> None:
	board = chess.Board()
	before = board.fen()
	assert resolve_uci_move(board, "E2E4").uci() == "e2e4"
	with pytest.raises(ValueError, match="Illegal UCI move"):
		resolve_uci_move(board, "e2e5")
	with pytest.raises(ValueError, match="Invalid UCI move"):
		resolve_uci_move(board, "not-a-move")
	assert board.fen() == before
