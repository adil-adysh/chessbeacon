from globalPlugins.accessibleLichess.accessible_lichess.ui.spectator_view_state import (
	SpectatorBoardViewState,
)


def test_spectator_view_state_initializes_focused_and_analysis_squares_together() -> None:
	state = SpectatorBoardViewState()

	assert state.focused_square == "e4"
	assert state.analysis_square == "e4"
	assert state.white_at_bottom is True


def test_spectator_analysis_square_tracks_the_initial_focus() -> None:
	state = SpectatorBoardViewState(focused_square="c6", white_at_bottom=False)

	assert state.focused_square == "c6"
	assert state.analysis_square == "c6"
	assert state.white_at_bottom is False
