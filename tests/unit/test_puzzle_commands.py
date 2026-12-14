import chess
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import parse_board_command
from globalPlugins.accessibleLichess.accessible_lichess.application.puzzle_navigation import (
	resolve_puzzle_move_command,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.puzzle_navigation import (
	execute_puzzle_navigation_command,
)


def _run(text: str, board: chess.Board | None = None):
	board = board or chess.Board()
	return execute_puzzle_navigation_command(
		parse_board_command(text),
		puzzle_id="daily-42",
		turn_white=board.turn,
		last_move=None,
		board=board,
		white_at_bottom=True,
	)


def test_view_board_commands_are_available_on_puzzle_board() -> None:
	board = chess.Board()
	fen = board.fen()

	assert _run("b e4", board).focus_target == "board"
	assert "White N pieces: b1, g1" in _run("p N", board).message
	assert _run("p A", board).message.startswith("White all pieces: a2, b2")
	assert _run("p a", board).message.startswith("Black all pieces: a8, b8")
	assert _run("s 1", board).message.startswith("Rank 1:")
	assert _run("last", board).message == "No moves have been made."
	assert _run("status", board).message == "White to move."
	assert _run("context", board).message == "Puzzle daily-42. White to move."
	assert _run("help", board).accepted
	assert board.fen() == fen


def test_engine_and_analysis_commands_are_not_executed_by_puzzle_navigation() -> None:
	board = chess.Board()
	fen = board.fen()
	for text in ("eval", "best", "stop", "analyze", "line 1(4)"):
		result = _run(text, board)
		assert not result.accepted
		assert "Engine commands are unavailable" in result.message
	assert board.fen() == fen


def test_shared_view_command_grammar_accepts_non_engine_puzzle_commands() -> None:
	for text in (
		"b e4", "p N", "s 1", "status", "context", "last", "readmoves", "e2e4",
		"value e4", "threats e4", "mobility e4", "compare e4 d4", "pieces", "weakpieces",
		"control e4", "access e4", "files", "file e", "rank 4", "diagonal d4",
		"whatif e2e4", "uncontrolled white",
	):
		assert parse_board_command(text)


def test_puzzle_move_command_resolves_san_and_uci_to_destination_focus() -> None:
	board = chess.Board()

	assert resolve_puzzle_move_command(board, "Nf3") == ("g1f3", "f3")
	assert resolve_puzzle_move_command(board, "g1f3") == ("g1f3", "f3")


def test_puzzle_help_omits_engine_commands() -> None:
	message = _run("help").message.casefold()

	assert "value" in message
	assert "engine, analysis-mode" in message
	assert "eval" not in message
	assert "best" not in message
