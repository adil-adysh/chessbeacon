from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_browser import (
	BroadcastAccountState,
	BroadcastBrowserState,
	DiscoverySource,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_filters import (
	EventFilter,
	EventSortOrder,
	GameFilter,
	RoundFilter,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_models import (
	BroadcastGame,
	BroadcastRound,
	BroadcastSearchPage,
	BroadcastTournament,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_navigation import (
	BroadcastNavigationState,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.broadcast_browser import (
	BroadcastAction,
	project_broadcast_browser,
)


def _event() -> BroadcastTournament:
	return BroadcastTournament("event001", "Event", "event", "https://lichess.org", ())


def test_events_projection_exposes_search_pagination_and_preview_action():
	state = BroadcastBrowserState(
		all_events=(_event(),),
		events=(_event(),),
		search_page=BroadcastSearchPage("world cup", 2, 12, 1, 3, (_event(),)),
		discovery_source=DiscoverySource.REMOTE_SEARCH,
	)
	projection = project_broadcast_browser(state)
	assert projection.title == "Official broadcasts"
	assert projection.rows[0].identity == "event001"
	assert projection.controls.remote_search
	assert projection.controls.previous_page.visible
	assert projection.controls.next_page.visible
	assert projection.controls.return_public.visible
	assert projection.controls.primary.action is BroadcastAction.OPEN_EVENT
	assert not projection.controls.primary.enabled


def test_round_and_game_projection_only_shows_the_current_page_filter():
	round_item = BroadcastRound("round001", "Round 1", "round", "https://lichess.org", True)
	game = BroadcastGame("game001", "White", "Black", "fen", (), (), None, "*", "*")
	rounds = BroadcastBrowserState(
		navigation=BroadcastNavigationState().open_event("event001"),
		all_rounds=(round_item,),
		rounds=(round_item,),
	)
	games = BroadcastBrowserState(
		navigation=BroadcastNavigationState().open_event("event001").open_round("round001"),
		all_games=(game,),
		games=(game,),
		connection_state="disconnected",
		retry_available=True,
		account=BroadcastAccountState(account_id="alice", client=object()),
	)
	assert project_broadcast_browser(rounds).controls.round_filter
	assert not project_broadcast_browser(rounds).controls.player_filter
	projection = project_broadcast_browser(games)
	assert projection.controls.player_filter
	assert projection.controls.retry.visible
	assert projection.controls.retry.enabled
	assert projection.controls.primary.action is BroadcastAction.OPEN_GAME


def test_clear_filters_action_tracks_status_color_and_sort_options():
	event_sorted = BroadcastBrowserState(
		event_filter=EventFilter(sort_order=EventSortOrder.DATE_DESCENDING),
	)
	assert project_broadcast_browser(event_sorted).controls.clear_filters.enabled is True

	round_status = BroadcastBrowserState(
		round_filter=RoundFilter(status="live"),
	)
	assert project_broadcast_browser(round_status).controls.clear_filters.enabled is True

	game_color = BroadcastBrowserState(
		game_filter=GameFilter(color="white"),
	)
	assert project_broadcast_browser(game_color).controls.clear_filters.enabled is True

	default_state = BroadcastBrowserState()
	assert project_broadcast_browser(default_state).controls.clear_filters.enabled is False
