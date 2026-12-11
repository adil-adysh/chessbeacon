from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_events import FeedbackOrigin
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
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


def test_single_live_move_uses_validated_color_and_san() -> None:
	board = BoardState("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 0 18")
	move = board.push_uci("g8f6")
	announcement = plan_spectator_live_announcement(
		game_id="game1", revision=2, view=SpectatorLiveView.LIVE_BOARD, moves=(move,), source_prefix="broadcast",
	)
	assert announcement is not None
	assert announcement.text == "Black played Nf6."
	assert announcement.category is AnnouncementCategory.GAME_EVENT
	assert announcement.event_id == "broadcast-move:game1:2"


@pytest.mark.parametrize("view", [
	SpectatorLiveView.LIVE_BOARD, SpectatorLiveView.ANALYSIS, SpectatorLiveView.ENGINE_PREVIEW,
])
def test_catchup_speaks_every_confirmed_move_in_order(view: SpectatorLiveView) -> None:
	board = BoardState()
	moves = tuple(board.push_uci(uci) for uci in ("e2e4", "e7e5", "g1f3"))
	announcement = plan_spectator_live_announcement(
		game_id="game1", revision=2, view=view, moves=moves, reconnected=True,
	)
	assert announcement is not None
	prefix = "Live game. " if view is SpectatorLiveView.ENGINE_PREVIEW else ""
	assert announcement.text == prefix + "White played e4. Black played e5. White played Nf3."


def test_empty_updates_and_plain_history_are_quiet() -> None:
	move = BoardState().push_uci("e2e4")
	assert plan_spectator_live_announcement(
		game_id="game1", revision=3, view=SpectatorLiveView.HISTORY, moves=(move,),
	) is None
	assert plan_spectator_live_announcement(
		game_id="game1", revision=3, view=SpectatorLiveView.LIVE_BOARD, moves=(),
	) is None


def test_confirmed_position_without_proven_moves_only_announces_the_position() -> None:
	announcement = plan_spectator_live_announcement(
		game_id="game1", revision=4, view=SpectatorLiveView.LIVE_BOARD,
		moves=(), latest_move_number=3, reconnected=True,
	)
	assert announcement is not None
	assert announcement.text == "Synchronized. Latest confirmed position: move 3."
	assert announcement.category is AnnouncementCategory.APPLICATION_STATE


def test_speech_coordinator_deduplicates_planned_announcement() -> None:
	coordinator = SpeechCoordinator()
	spoken: list[str] = []
	move = BoardState().push_uci("e2e4")
	announcement = plan_spectator_live_announcement(
		game_id="game1", revision=2, view=SpectatorLiveView.LIVE_BOARD, moves=(move,), source_prefix="broadcast",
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
