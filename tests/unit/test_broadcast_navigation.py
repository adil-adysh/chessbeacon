from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_navigation import (
	BroadcastNavigationState,
	BroadcastPage,
	ListSelectionState,
	adjacent_visible_identity,
)


def test_selection_restores_remembered_identity_when_filter_is_cleared():
	selection = ListSelectionState().with_visible(("e1", "e2")).highlight("e2").commit()
	filtered = selection.with_visible(("e1",))
	assert filtered.highlighted_id is None
	assert filtered.committed_id == "e2"
	assert filtered.with_visible(("e1", "e2")).highlighted_id == "e2"


def test_navigation_back_preserves_selected_event_and_round_context():
	navigation = BroadcastNavigationState().open_event("e1").open_round("r1").open_game("g1")
	assert navigation.page is BroadcastPage.SPECTATOR
	navigation = navigation.back()
	assert navigation.page is BroadcastPage.GAMES
	assert navigation.event_id == "e1"
	assert navigation.round_id == "r1"
	assert navigation.game_id == "g1"
	assert navigation.back().page is BroadcastPage.ROUNDS


def test_adjacent_game_navigation_stays_within_visible_filtered_order():
	visible = ("g1", "g3", "g8")
	assert adjacent_visible_identity(visible, "g3", -1) == "g1"
	assert adjacent_visible_identity(visible, "g3", 1) == "g8"
	assert adjacent_visible_identity(visible, "g1", -1) is None
	assert adjacent_visible_identity(visible, "g8", 1) is None
	assert adjacent_visible_identity(visible, "hidden-game", 1) is None


def test_reopening_current_level_does_not_duplicate_back_stack_entries():
	nav = BroadcastNavigationState().open_event("e1").open_event("e1")
	assert nav.page is BroadcastPage.ROUNDS
	assert nav.stack == (BroadcastPage.EVENTS,)
	assert nav.back().page is BroadcastPage.EVENTS

	games = nav.open_round("r1").open_round("r2")
	assert games.page is BroadcastPage.GAMES
	assert games.stack == (BroadcastPage.EVENTS, BroadcastPage.ROUNDS)
	assert games.back().page is BroadcastPage.ROUNDS
