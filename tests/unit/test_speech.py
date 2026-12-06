import pytest

from addon.globalPlugins.accessibleLichess.accessible_lichess.controller.interaction_mode import (
	InteractionMode,
)
from addon.globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	EngineOptions,
	ExplorationLineResult,
	ExplorationResult,
	Variation,
)
from addon.globalPlugins.accessibleLichess.accessible_lichess.presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
	SpeechCoordinator,
	SpeechEvent,
	format_exploration_line,
	format_exploration_request,
	format_exploration_summary,
	format_interaction_mode,
)


def event(
	text: str,
	*,
	category: AnnouncementCategory = AnnouncementCategory.GAME_EVENT,
	priority: AnnouncementPriority = AnnouncementPriority.NORMAL,
	session: str = "game-a",
	revision: int | None = 1,
	event_id: str | None = "opponent-move",
) -> SpeechEvent:
	return SpeechEvent(text, category, priority, "test", session, revision, event_id)


def test_mode_and_exploration_speech_is_concise_and_partial_is_explicit() -> None:
	line = ExplorationLineResult(
		rank_path=(2, 1), uci_moves=("d2d4",), san_moves=("d4",), final_fen="fen",
		score_cp=35, mate=None, depth=18, stage_depths=(16, 18), elapsed_ms=500,
		settings=EngineOptions(), complete=False, explanation="Engine returned 1 of 4 requested plies",
	)
	result = ExplorationResult("job", "branch-position", (line,), 4, False, requested_count=3, available_count=1)

	assert format_interaction_mode(InteractionMode.ANALYZE) == "Analyze mode."
	assert format_exploration_summary(result) == (
		"Found 1 of 3 requested engine lines. Press Alt Shift D to explore. Escape returns to the starting position."
	)
	assert format_exploration_line(line) == (
		"Line 2: d4. White advantage, 0.3 pawns. Depth 18. Partial. Engine returned 1 of 4 requested plies"
	)
	assert format_exploration_request((2, 1), 4) == "Exploring rank 2 then rank 1 for 4 plies."
	assert format_exploration_request((), 8, line_count=4) == "Exploring up to 4 engine lines for 8 plies."


def test_continued_exploration_speech_names_the_ply_it_continues_from() -> None:
	assert format_exploration_request((1, 2), 4, continued_from_ply=6) == (
		"Exploring rank 1 then rank 2 for 4 plies. Continuing from the current line position at ply 6."
	)
	assert format_exploration_request((), 8, line_count=2, continued_from_ply=3) == (
		"Exploring up to 2 engine lines for 8 plies. Continuing from the current line position at ply 3."
	)
	with pytest.raises(ValueError, match="positive ply"):
		format_exploration_request((1,), 4, continued_from_ply=0)


def test_same_semantic_event_is_announced_once_per_session_revision() -> None:
	coordinator = SpeechCoordinator()
	coordinator.set_foreground_session("game-a")
	spoken: list[str] = []

	assert coordinator.announce(event("Opponent moved Nf3."), spoken.append)
	assert not coordinator.announce(event("Opponent moved knight to f3."), spoken.append)
	assert spoken == ["Opponent moved Nf3."]


def test_different_revision_or_session_is_a_new_event() -> None:
	coordinator = SpeechCoordinator()
	coordinator.set_foreground_session("game-a")
	spoken: list[str] = []

	coordinator.announce(event("Opponent moved Nf3."), spoken.append)
	coordinator.announce(event("Opponent moved Nf3.", revision=2), spoken.append)
	coordinator.set_foreground_session("game-b")
	coordinator.announce(event("Opponent moved Nf3.", session="game-b"), spoken.append)

	assert spoken == ["Opponent moved Nf3.", "Opponent moved Nf3.", "Opponent moved Nf3."]


def test_user_requested_identical_information_remains_repeatable() -> None:
	coordinator = SpeechCoordinator()
	coordinator.set_foreground_session("game-a")
	spoken: list[str] = []
	requested = event(
		"E4, white pawn.",
		category=AnnouncementCategory.USER_REQUESTED,
		priority=AnnouncementPriority.USER_REQUESTED,
		event_id="read-square-e4",
	)

	coordinator.announce(requested, spoken.append)
	coordinator.announce(requested, spoken.append)

	assert spoken == ["E4, white pawn.", "E4, white pawn."]


def test_background_status_from_hidden_session_is_suppressed() -> None:
	coordinator = SpeechCoordinator()
	coordinator.set_foreground_session("game-b")
	spoken: list[str] = []

	assert not coordinator.announce(
		event(
			"Refreshing games.",
			category=AnnouncementCategory.BACKGROUND,
			priority=AnnouncementPriority.BACKGROUND,
		),
		spoken.append,
	)
	assert spoken == []


def test_background_progress_is_suppressed_briefly_after_a_user_requested_read() -> None:
	clock = [10.0]
	coordinator = SpeechCoordinator(clock=lambda: clock[0])
	coordinator.set_foreground_session("game-a")
	spoken: list[str] = []
	requested = event(
		"E4, white pawn.",
		category=AnnouncementCategory.USER_REQUESTED,
		priority=AnnouncementPriority.USER_REQUESTED,
		event_id="read-square-e4",
	)
	background = event(
		"Refreshing games.",
		category=AnnouncementCategory.BACKGROUND,
		priority=AnnouncementPriority.BACKGROUND,
		event_id="refresh-started",
	)

	assert coordinator.announce(requested, spoken.append)
	assert not coordinator.announce(background, spoken.append)
	clock[0] += 2.1
	assert coordinator.announce(background, spoken.append)
	assert spoken == ["E4, white pawn.", "Refreshing games."]


def test_hidden_session_game_events_are_suppressed_but_critical_events_can_interrupt() -> None:
	coordinator = SpeechCoordinator()
	coordinator.set_foreground_session("game-b")
	spoken: list[str] = []

	assert not coordinator.announce(event("Opponent moved Nf3."), spoken.append)
	assert coordinator.announce(
		event("The game ended.", priority=AnnouncementPriority.CRITICAL, event_id="game-ended"),
		spoken.append,
	)
	assert spoken == ["The game ended."]


def test_critical_event_is_not_suppressed_by_foreground_session() -> None:
	coordinator = SpeechCoordinator()
	coordinator.set_foreground_session("game-b")
	spoken: list[str] = []
	game_over = event(
		"Checkmate. Black wins.",
		category=AnnouncementCategory.GAME_EVENT,
		priority=AnnouncementPriority.CRITICAL,
		event_id="game-finished",
	)

	assert coordinator.announce(game_over, spoken.append)
	assert spoken == ["Checkmate. Black wins."]


def test_invalidated_session_rejects_late_callbacks() -> None:
	coordinator = SpeechCoordinator()
	spoken: list[str] = []
	coordinator.invalidate_session("game-a")
	coordinator.set_foreground_session("game-a")

	assert not coordinator.announce(event("Late move."), spoken.append)
	assert coordinator.foreground_session is None
	assert spoken == []


def test_same_text_with_distinct_semantic_events_is_announced_twice() -> None:
	coordinator = SpeechCoordinator()
	coordinator.set_foreground_session("game-a")
	spoken: list[str] = []

	coordinator.announce(event("Connected."), spoken.append)
	coordinator.announce(event("Connected.", revision=2, event_id="connection-restored"), spoken.append)

	assert spoken == ["Connected.", "Connected."]


def test_board_line_speech_accepts_an_ordinary_engine_variation():
	line = Variation(1, 34, None, ("e2e4",), ("e4",), 18)
	assert "e4" in format_exploration_line(line)


def test_exploration_failure_speech_distinguishes_stage_and_command_deadlines():
	stage = ExplorationResult("job", "source", (), 4, False, "stage_timeout")
	command = ExplorationResult("job", "source", (), 4, False, "overall_timeout")
	assert format_exploration_summary(stage) == "An engine search timed out. Try a lower depth, node limit, or search time."
	assert format_exploration_summary(command) == "Exploration timed out. Try fewer ranks, fewer lines, or a shorter continuation."
	assert format_exploration_request((1,), 1) == "Exploring rank 1 for 1 ply."
