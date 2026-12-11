from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.presentation.announcements import (
	format_legal_move_list,
	format_move_announcement,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.move_speech import Verbosity
from globalPlugins.accessibleLichess.accessible_lichess.presentation.spectator_live import (
	SpectatorLiveView,
	plan_spectator_live_announcement,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.speech import SpeechCoordinator


def test_speech_preference_is_read_at_presentation_time():
	level = Verbosity.ADVANCED
	speech = SpeechCoordinator(verbosity=lambda: level)
	board = BoardState()
	e4 = board.push_uci("e2e4")
	assert "from e2" not in format_move_announcement(e4, board, verbosity=speech.verbosity)
	level = Verbosity.BEGINNER
	detail = format_move_announcement(e4, board, verbosity=speech.verbosity)
	assert "from e2 to e4" in detail


def test_detailed_speech_keeps_all_pinned_live_moves_in_order():
	board = BoardState()
	moves = (board.push_uci("e2e4"), board.push_uci("e7e5"))
	event = plan_spectator_live_announcement(
		game_id="watch",
		revision=2,
		view=SpectatorLiveView.ENGINE_PREVIEW,
		moves=moves,
		verbosity=Verbosity.BEGINNER,
	)
	assert event is not None
	assert event.text.startswith("Live game. ")
	assert event.text.index("from e2") < event.text.index("from e7")



def test_legal_move_shortcut_uses_the_same_three_profiles():
	board = BoardState("4k1n1/8/8/8/8/8/8/4K3 b - - 0 16")
	for level, expected in (
		(Verbosity.BEGINNER, "Black knight from g8 to f6"),
		(Verbosity.INTERMEDIATE, "Black knight f6"),
		(Verbosity.ADVANCED, "Black Nf6"),
	):
		text = format_legal_move_list(board, "g8", captures_only=False, verbosity=level)
		assert expected in text
		assert board.board.fullmove_number == 16
