from globalPlugins.accessibleLichess.accessible_lichess.lichess.models import OnlineGameSnapshot
from globalPlugins.accessibleLichess.accessible_lichess.presentation.online_controls import (
	format_ongoing_game_count,
	project_challenge_controls,
	project_matchmaking_controls,
	project_ongoing_game_openability,
	project_online_game_controls,
)


def _snapshot(
	status: str = "started",
	*,
	offered_by: str | None = None,
	takeback_by: str | None = None,
	moves: tuple[str, ...] = (),
	gone: bool = False,
	claim_seconds: int | None = None,
) -> OnlineGameSnapshot:
	return OnlineGameSnapshot(
		game_id="game-1",
		player_color="white",
		opponent="opponent",
		variant="standard",
		rated=False,
		moves=moves,
		fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		turn="white",
		status=status,
		winner=None,
		draw_offered_by=offered_by,
		takeback_offered_by=takeback_by,
		opponent_gone=gone,
		opponent_gone_claim_seconds=claim_seconds,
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


def test_finalizing_connection_hides_actions_even_when_last_snapshot_is_started() -> None:
	controls = project_online_game_controls(
		_snapshot(), connected=True, busy=False, actions_allowed=False
	)
	assert not any((
		controls.offer_draw_visible,
		controls.accept_draw_visible,
		controls.decline_draw_visible,
		controls.resign_visible,
	))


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
	assert controls.offer_draw_visible is False
	assert controls.accept_draw_enabled is True
	assert controls.decline_draw_visible is True
	assert controls.decline_draw_enabled is True


def test_own_draw_offer_does_not_expose_accept_or_decline() -> None:
	controls = project_online_game_controls(_snapshot(offered_by="white"), connected=True, busy=False)

	assert controls.accept_draw_visible is False
	assert controls.decline_draw_visible is False
	assert controls.offer_draw_visible is False
	assert controls.offer_draw_enabled is False


def test_busy_online_action_disables_controls_without_hiding_them() -> None:
	controls = project_online_game_controls(_snapshot(offered_by="black"), connected=True, busy=True)

	assert controls.offer_draw_visible is False
	assert controls.offer_draw_enabled is False
	assert controls.accept_draw_visible is True
	assert controls.accept_draw_enabled is False
	assert controls.resign_visible is True
	assert controls.resign_enabled is False


def test_takeback_controls_require_a_playable_game_and_a_clear_offer() -> None:
	fresh = project_online_game_controls(
		_snapshot(moves=("e2e4",)), connected=True, busy=False,
	)
	assert fresh.takeback_request_visible
	assert fresh.takeback_request_enabled
	assert not fresh.takeback_accept_visible
	assert not fresh.takeback_decline_visible

	no_moves = project_online_game_controls(_snapshot(), connected=True, busy=False)
	assert not no_moves.takeback_request_visible

	incoming = project_online_game_controls(
		_snapshot(moves=("e2e4",), takeback_by="black"), connected=True, busy=False,
	)
	assert not incoming.takeback_request_visible
	assert incoming.takeback_accept_visible
	assert incoming.takeback_accept_enabled
	assert incoming.takeback_decline_visible

	busy = project_online_game_controls(
		_snapshot(moves=("e2e4",), takeback_by="black"), connected=True, busy=True,
	)
	assert busy.takeback_accept_visible
	assert not busy.takeback_accept_enabled
	assert not busy.takeback_decline_enabled

	reconnecting = project_online_game_controls(
		_snapshot(moves=("e2e4",), takeback_by="black"),
		connected=True,
		busy=False,
		actions_allowed=False,
	)
	assert not reconnecting.takeback_accept_visible
	assert not reconnecting.takeback_decline_visible


def test_claim_actions_wait_for_the_countdown_and_clear_on_reconnect() -> None:
	waiting = project_online_game_controls(
		_snapshot(gone=True, claim_seconds=45),
		connected=True,
		busy=False,
		claim_eligible=False,
	)
	assert not waiting.claim_victory_visible
	assert not waiting.claim_draw_visible

	ready = project_online_game_controls(
		_snapshot(gone=True, claim_seconds=45),
		connected=True,
		busy=False,
		claim_eligible=True,
	)
	assert ready.claim_victory_visible
	assert ready.claim_victory_enabled
	assert ready.claim_draw_visible
	assert ready.claim_draw_enabled

	busy = project_online_game_controls(
		_snapshot(gone=True, claim_seconds=45),
		connected=True,
		busy=True,
		claim_eligible=True,
	)
	assert busy.claim_victory_visible
	assert not busy.claim_victory_enabled

	reconnected = project_online_game_controls(
		_snapshot(gone=False),
		connected=True,
		busy=False,
		claim_eligible=True,
	)
	assert not reconnected.claim_victory_visible
	assert not reconnected.claim_draw_visible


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
	assert (incoming.accept_visible, incoming.decline_visible, incoming.cancel_visible) == (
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
	assert (outgoing.accept_visible, outgoing.decline_visible, outgoing.cancel_visible) == (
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
	assert not any((controls.accept_visible, controls.decline_visible, controls.cancel_visible))

	busy = project_challenge_controls(
		selected_challenge_id="incoming-1",
		incoming_challenge_ids=frozenset({"incoming-1"}),
		outgoing_challenge_ids=frozenset({"outgoing-1"}),
		busy=True,
	)
	assert not any((busy.accept_enabled, busy.decline_enabled, busy.cancel_enabled))
	assert busy.create_enabled is False
	stale = project_challenge_controls(
		selected_challenge_id="incoming-1",
		incoming_challenge_ids=frozenset({"incoming-1"}),
		outgoing_challenge_ids=frozenset({"outgoing-1"}),
		busy=False,
		repository_fresh=False,
	)
	assert not any((stale.accept_visible, stale.decline_visible, stale.cancel_visible))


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


def test_matchmaking_configuration_requires_ready_account_stream_and_idle_game() -> None:
	ready = project_matchmaking_controls(
		account_ready=True,
		event_stream_ready=True,
		active_game=False,
		operation_busy=False,
		configuration_open=False,
		searching=False,
		canceling=False,
	)
	assert ready.configure_visible and ready.configure_enabled
	assert not ready.configuration_visible and not ready.start_visible
	assert not ready.cancel_configuration_visible

	for state, expected_visible in (
		({"account_ready": False, "event_stream_ready": True, "active_game": False}, False),
		({"account_ready": True, "event_stream_ready": False, "active_game": False}, True),
		({"account_ready": True, "event_stream_ready": True, "active_game": True}, False),
	):
		blocked = project_matchmaking_controls(
			**state,
			operation_busy=False,
			configuration_open=True,
			searching=False,
			canceling=False,
		)
		assert blocked.start_visible is expected_visible
		assert not blocked.start_enabled
		assert blocked.cancel_configuration_visible


def test_matchmaking_search_uses_immutable_progress_and_canceling_state() -> None:
	controls = project_matchmaking_controls(
		account_ready=True,
		event_stream_ready=True,
		active_game=False,
		operation_busy=False,
		configuration_open=True,
		searching=True,
		canceling=True,
	)
	assert controls.progress_visible
	assert not controls.configuration_visible
	assert not controls.start_visible
	assert not controls.cancel_configuration_visible
	assert controls.cancel_visible
	assert not controls.cancel_enabled


def test_ongoing_game_count_explains_an_active_filter() -> None:
	assert format_ongoing_game_count(3, 3) == "3 ongoing games"
	assert format_ongoing_game_count(1, 1) == "1 ongoing game"
	assert format_ongoing_game_count(1, 3, "My turn") == "1 of 3 ongoing games (My turn)"
	assert format_ongoing_game_count(0, 3, "My turn") == "0 of 3 ongoing games (My turn)"
	assert format_ongoing_game_count(0, 0) == "0 ongoing games"


def test_ongoing_game_openability_matches_the_lobby_button_contract() -> None:
	from types import SimpleNamespace

	game = SimpleNamespace(game_id="game-1", variant="standard", board_compatible=True)
	assert project_ongoing_game_openability(
		game, account_ready=True, current_game_id=None,
	).available
	for candidate, current_game_id, expected_reason in (
		(SimpleNamespace(game_id="game-1", variant="standard", board_compatible=False), None, "unavailable"),
		(SimpleNamespace(game_id="game-1", variant="chess960", board_compatible=True), None, "unsupported"),
		(game, "game-2", "Another online game"),
	):
		result = project_ongoing_game_openability(
			candidate, account_ready=True, current_game_id=current_game_id,
		)
		assert not result.available
		assert expected_reason in result.unavailable_reason

	unauthenticated = project_ongoing_game_openability(
		game, account_ready=False, current_game_id=None,
	)
	assert not unauthenticated.available
	assert "Connect to Lichess" in unauthenticated.unavailable_reason
