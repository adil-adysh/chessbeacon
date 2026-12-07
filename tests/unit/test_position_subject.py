import chess
from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import DisplayKind
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.presentation.position_subject import (
	last_move_of_display,
)


def _game_board() -> tuple[BoardState, object]:
	"""A source position rendered from a FEN (no stack) plus its cursor record."""
	history = BoardState()
	for uci in ("e2e4", "e7e5"):
		history.push_uci(uci)
	cursor_move = history.last_move
	return BoardState(history.fen), cursor_move


def test_source_position_falls_back_to_the_cursor_record_when_the_board_has_no_stack() -> None:
	board, cursor_move = _game_board()
	assert board.last_move is None
	assert last_move_of_display(board, kind=DisplayKind.SOURCE, cursor_move=cursor_move) is cursor_move


def test_engine_preview_uses_only_its_own_displayed_position() -> None:
	board, cursor_move = _game_board()
	assert last_move_of_display(board, kind=DisplayKind.ENGINE_PREVIEW, cursor_move=cursor_move) is None


def test_analysis_branch_uses_only_its_own_displayed_position() -> None:
	board, cursor_move = _game_board()
	assert last_move_of_display(board, kind=DisplayKind.ANALYSIS_BRANCH, cursor_move=cursor_move) is None


def test_a_displayed_position_with_a_move_stack_describes_its_own_last_move() -> None:
	preview = chess.Board("4k3/8/8/8/8/8/8/4K2R w - - 0 25")
	preview.push_uci("h1h2")
	displayed = BoardState(preview)
	record = last_move_of_display(displayed, kind=DisplayKind.ENGINE_PREVIEW, cursor_move=None)
	assert record is not None
	assert record.san == "Rh2"
	assert record.color == "white"
	assert record.move_number == 25
