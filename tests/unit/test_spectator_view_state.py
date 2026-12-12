from globalPlugins.accessibleLichess.accessible_lichess.lichess.tournament_watch import (
	TournamentGame,
	TournamentWatchEvent,
)
from globalPlugins.accessibleLichess.accessible_lichess.ui.spectator_view_state import (
	SpectatorBoardViewState,
	TournamentGameListState,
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


def test_tournament_game_list_clears_and_rejects_old_tournament_events_on_selection_change() -> None:
	game = TournamentGame("game0001", "White", "Black", "standard", "blitz", True)
	event = TournamentWatchEvent(
		"game",
		game=game,
		request_id=3,
		tournament_id="arena001",
	)
	state = TournamentGameListState().select_tournament("arena001").begin_request(3)
	state = state.add_event(event)
	assert state.games == (game,)

	state = state.select_tournament("arena002")
	assert state.games == ()
	assert state.request_id is None
	assert state.accepts(event) is False


def test_tournament_game_list_clears_when_refreshed_tournament_disappears() -> None:
	state = TournamentGameListState(selected_tournament_id="arena001", request_id=4)
	state = state.select_tournament(None)
	assert state.selected_tournament_id is None
	assert state.request_id is None
	assert state.games == ()


def test_tournament_game_list_finishes_a_request_without_discarding_its_games() -> None:
	game = TournamentGame("game0001", "White", "Black", "standard", "blitz", True)
	game_event = TournamentWatchEvent("game", game=game, request_id=9, tournament_id="arena001")
	complete_event = TournamentWatchEvent("games_complete", request_id=9, tournament_id="arena001")
	state = TournamentGameListState().select_tournament("arena001").begin_request(9)
	state = state.add_event(game_event)

	finished = state.finish_request(complete_event)

	assert finished.games == (game,)
	assert finished.active_request_id is None
	assert finished.accepts(game_event) is False
	assert state.active_request_id == 9
