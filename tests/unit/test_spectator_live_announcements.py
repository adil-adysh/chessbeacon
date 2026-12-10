from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_events import FeedbackOrigin
from globalPlugins.accessibleLichess.accessible_lichess.presentation.spectator_live import (
	SpectatorLiveView,
	plan_spectator_live_announcement,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
	SpeechCoordinator,
	SpeechEvent,
)


@pytest.mark.parametrize(
	("view", "move_count", "reconnected", "expected"),
	[
		("live_board", 2, False, FeedbackOrigin.LIVE),
		("live_board", 1, True, FeedbackOrigin.CATCH_UP),
		("history", 1, True, None),
		("analysis", 2, False, FeedbackOrigin.CATCH_UP),
		("engine_preview", 1, False, FeedbackOrigin.LIVE),
		("engine_preview", 2, False, FeedbackOrigin.CATCH_UP),
		("engine_preview", 0, True, None),
	],
)
def test_view_selects_sound_for_confirmed_moves(view, move_count, reconnected, expected) -> None:
	assert SpectatorLiveView(view).sound_origin(move_count, reconnected=reconnected) is expected


def test_single_ply_synchronized_live_announces_move() -> None:
	announcement = plan_spectator_live_announcement(
		game_id="game1",
		revision=2,
		previous_turns=0,
		previous_fen="fen0",
		current_turns=1,
		current_fen="fen1",
		current_move_number=1,
		view=SpectatorLiveView.LIVE_BOARD,
		reconnected=False,
		move_text="e4",
		source_prefix="broadcast",
	)
	assert announcement is not None
	assert announcement.text == "White played e4."
	assert announcement.category is AnnouncementCategory.GAME_EVENT
	assert announcement.event_id == "broadcast-move:game1:2"


def test_single_ply_from_custom_black_to_move_position_announces_black():
	announcement = plan_spectator_live_announcement(
		game_id="game1",
		revision=3,
		previous_turns=0,
		previous_fen="custom-start",
		current_turns=1,
		current_fen="after-black-move",
		current_move_number=18,
		view=SpectatorLiveView.LIVE_BOARD,
		move_text="Nf6",
		starting_turn="black",
	)
	assert announcement is not None
	assert announcement.text == "Black played Nf6."


def test_repeated_history_and_metadata_only_updates_are_suppressed() -> None:
	# Repeated PGN / same turns and FEN
	assert (
		plan_spectator_live_announcement(
			game_id="game1",
			revision=3,
			previous_turns=4,
			previous_fen="fen4",
			current_turns=4,
			current_fen="fen4",
			current_move_number=2,
			view=SpectatorLiveView.LIVE_BOARD,
			move_text="Nf6",
		)
		is None
	)
	# Metadata-only (turns incremented in error or same FEN)
	assert (
		plan_spectator_live_announcement(
			game_id="game1",
			revision=4,
			previous_turns=4,
			previous_fen="fen4",
			current_turns=5,
			current_fen="fen4",
			current_move_number=3,
			view=SpectatorLiveView.LIVE_BOARD,
			move_text="d4",
		)
		is None
	)


def test_reconnect_one_ply_and_multiple_plies_announce_latest_confirmed_position() -> None:
	one_ply = plan_spectator_live_announcement(
		game_id="game1",
		revision=5,
		previous_turns=4,
		previous_fen="fen4",
		current_turns=5,
		current_fen="fen5",
		current_move_number=3,
		view=SpectatorLiveView.LIVE_BOARD,
		reconnected=True,
		move_text="d4",
	)
	assert one_ply is not None
	assert one_ply.text == "Synchronized. Latest confirmed position: move 3."
	assert one_ply.category is AnnouncementCategory.APPLICATION_STATE

	multi_ply = plan_spectator_live_announcement(
		game_id="game1",
		revision=6,
		previous_turns=4,
		previous_fen="fen4",
		current_turns=8,
		current_fen="fen8",
		current_move_number=4,
		view=SpectatorLiveView.LIVE_BOARD,
		reconnected=True,
		move_text="Bg4",
	)
	assert multi_ply is not None
	assert multi_ply.text == "Synchronized. Latest confirmed position: move 4."
	assert multi_ply.category is AnnouncementCategory.APPLICATION_STATE


def test_multi_ply_catchup_without_reconnect_announces_latest_confirmed_position() -> None:
	announcement = plan_spectator_live_announcement(
		game_id="game1",
		revision=7,
		previous_turns=2,
		previous_fen="fen2",
		current_turns=5,
		current_fen="fen5",
		current_move_number=3,
		view=SpectatorLiveView.LIVE_BOARD,
		reconnected=False,
		move_text="d4",
	)
	assert announcement is not None
	assert announcement.text == "Latest confirmed position: move 3."
	assert announcement.category is AnnouncementCategory.APPLICATION_STATE


def test_plain_history_review_suppresses_unsolicited_speech() -> None:
	for reconnected in (False, True):
		for current_turns in (1, 4):
			assert (
				plan_spectator_live_announcement(
					game_id="game1",
					revision=10,
					previous_turns=0,
					previous_fen="fen0",
					current_turns=current_turns,
					current_fen=f"fen{current_turns}",
					current_move_number=1,
					view=SpectatorLiveView.HISTORY,
					reconnected=reconnected,
					move_text="e4",
				)
				is None
			)


def test_analyze_mode_announces_latest_live_move_when_not_following_live() -> None:
	announcement = plan_spectator_live_announcement(
		game_id="game1",
		revision=11,
		previous_turns=6,
		previous_fen="reviewed-fen",
		current_turns=7,
		current_fen="latest-fen",
		current_move_number=4,
		view=SpectatorLiveView.ANALYSIS,
		move_text="e5",
	)

	assert announcement is not None
	assert announcement.text == "White played e5."
	assert announcement.category is AnnouncementCategory.GAME_EVENT


def test_analyze_mode_catchup_speaks_only_latest_confirmed_move() -> None:
	announcement = plan_spectator_live_announcement(
		game_id="game1",
		revision=12,
		previous_turns=4,
		previous_fen="reviewed-fen",
		current_turns=8,
		current_fen="latest-fen",
		current_move_number=5,
		view=SpectatorLiveView.ANALYSIS,
		reconnected=True,
		move_text="Nf6",
	)

	assert announcement is not None
	assert announcement.text == "Black played Nf6."
	assert announcement.category is AnnouncementCategory.GAME_EVENT


def test_initial_load_returns_none() -> None:
	assert (
		plan_spectator_live_announcement(
			game_id="game1",
			revision=1,
			previous_turns=None,
			previous_fen=None,
			current_turns=1,
			current_fen="fen1",
			current_move_number=1,
			view=SpectatorLiveView.LIVE_BOARD,
			move_text="e4",
		)
		is None
	)


def test_speech_coordinator_deduplicates_planned_announcement() -> None:
	coordinator = SpeechCoordinator()
	spoken: list[str] = []
	announcement = plan_spectator_live_announcement(
		game_id="game1",
		revision=2,
		previous_turns=0,
		previous_fen="fen0",
		current_turns=1,
		current_fen="fen1",
		current_move_number=1,
		view=SpectatorLiveView.LIVE_BOARD,
		move_text="e4",
		source_prefix="broadcast",
	)
	assert announcement is not None
	event = SpeechEvent(
		text=announcement.text,
		category=announcement.category,
		priority=AnnouncementPriority.NORMAL,
		source="spectator-workspace",
		session_id=None,
		revision=2,
		event_id=announcement.event_id,
	)
	assert coordinator.announce(event, spoken.append) is True
	assert coordinator.announce(event, spoken.append) is False
	assert spoken == ["White played e4."]
