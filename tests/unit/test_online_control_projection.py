from globalPlugins.accessibleLichess.accessible_lichess.lichess.models import OnlineGameSnapshot
from globalPlugins.accessibleLichess.accessible_lichess.presentation.online_controls import (
	project_challenge_controls,
	project_online_game_controls,
)


def _snapshot(status: str = "started", *, offered_by: str | None = None) -> OnlineGameSnapshot:
	return OnlineGameSnapshot(
		game_id="game-1",
		player_color="white",
		opponent="opponent",
		variant="standard",
		rated=False,
		moves=(),
		fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		turn="white",
		status=status,
		winner=None,
		draw_offered_by=offered_by,
	)


def test_no_open_game_hides_all_online_game_actions() -> None:
	controls = project_online_game_controls(None, connected=True, busy=False)

	assert not any((
		controls.offer_draw_visible,
		controls.accept_draw_visible,
		controls.decline_draw_visible,
		controls.resign_visible,
	))


def test_finished_game_hides_actions_even_when_the_session_is_connected() -> None:
	controls = project_online_game_controls(_snapshot("resign"), connected=True, busy=False)

	assert controls.offer_draw_visible is False
	assert controls.accept_draw_visible is False
	assert controls.resign_visible is False


def test_active_game_offers_draw_and_resignation() -> None:
	controls = project_online_game_controls(_snapshot(), connected=True, busy=False)

	assert controls.offer_draw_visible is True
	assert controls.offer_draw_enabled is True
	assert controls.accept_draw_visible is False
	assert controls.decline_draw_visible is False
	assert controls.resign_visible is True
	assert controls.resign_enabled is True


def test_incoming_draw_offer_exposes_accept_and_decline() -> None:
	controls = project_online_game_controls(_snapshot(offered_by="black"), connected=True, busy=False)

	assert controls.offer_draw_enabled is False
	assert controls.accept_draw_visible is True
	assert controls.accept_draw_enabled is True
	assert controls.decline_draw_visible is True
	assert controls.decline_draw_enabled is True


def test_own_draw_offer_does_not_expose_accept_or_decline() -> None:
	controls = project_online_game_controls(_snapshot(offered_by="white"), connected=True, busy=False)

	assert controls.accept_draw_visible is False
	assert controls.decline_draw_visible is False
	assert controls.offer_draw_enabled is False


def test_busy_online_action_disables_controls_without_hiding_them() -> None:
	controls = project_online_game_controls(_snapshot(offered_by="black"), connected=True, busy=True)

	assert controls.offer_draw_visible is True
	assert controls.offer_draw_enabled is False
	assert controls.accept_draw_visible is True
	assert controls.accept_draw_enabled is False
	assert controls.resign_visible is True
	assert controls.resign_enabled is False


def test_challenge_actions_depend_on_selection_direction() -> None:
	incoming = project_challenge_controls(
		selected_challenge_id="incoming-1",
		incoming_challenge_ids=frozenset({"incoming-1"}),
		outgoing_challenge_ids=frozenset({"outgoing-1"}),
		busy=False,
	)
	assert (incoming.accept_enabled, incoming.decline_enabled, incoming.cancel_enabled) == (
		True,
		True,
		False,
	)
	assert incoming.create_visible is True
	assert incoming.create_enabled is True

	outgoing = project_challenge_controls(
		selected_challenge_id="outgoing-1",
		incoming_challenge_ids=frozenset({"incoming-1"}),
		outgoing_challenge_ids=frozenset({"outgoing-1"}),
		busy=False,
	)
	assert (outgoing.accept_enabled, outgoing.decline_enabled, outgoing.cancel_enabled) == (
		False,
		False,
		True,
	)


def test_challenge_actions_require_selection_and_an_idle_account() -> None:
	controls = project_challenge_controls(
		selected_challenge_id=None,
		incoming_challenge_ids=frozenset({"incoming-1"}),
		outgoing_challenge_ids=frozenset({"outgoing-1"}),
		busy=False,
	)
	assert not any((controls.accept_enabled, controls.decline_enabled, controls.cancel_enabled))

	busy = project_challenge_controls(
		selected_challenge_id="incoming-1",
		incoming_challenge_ids=frozenset({"incoming-1"}),
		outgoing_challenge_ids=frozenset({"outgoing-1"}),
		busy=True,
	)
	assert not any((busy.accept_enabled, busy.decline_enabled, busy.cancel_enabled))
	assert busy.create_enabled is False


def test_challenge_creation_requires_a_connected_account() -> None:
	disconnected = project_challenge_controls(
		selected_challenge_id=None,
		incoming_challenge_ids=frozenset(),
		outgoing_challenge_ids=frozenset(),
		busy=False,
		connected=False,
	)
	assert disconnected.create_visible is False
	assert disconnected.create_enabled is False
