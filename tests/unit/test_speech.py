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
	FeedbackKind,
	SpeechCoordinator,
	SpeechEvent,
	feedback_level,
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


def test_interaction_kind_infers_the_same_category_and_priority_everywhere() -> None:
	assert feedback_level(FeedbackKind.USER_QUERY) == (
		AnnouncementCategory.USER_REQUESTED,
		AnnouncementPriority.USER_REQUESTED,
	)
	assert feedback_level(FeedbackKind.MOVE_EVENT) == (
		AnnouncementCategory.GAME_EVENT,
		AnnouncementPriority.NORMAL,
	)
	assert feedback_level(FeedbackKind.BACKGROUND_PROGRESS) == (
		AnnouncementCategory.BACKGROUND,
		AnnouncementPriority.BACKGROUND,
	)
	assert feedback_level(FeedbackKind.CRITICAL_RESULT) == (
		AnnouncementCategory.GAME_EVENT,
		AnnouncementPriority.CRITICAL,
	)


START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def test_mode_and_exploration_speech_is_concise_and_partial_is_explicit() -> None:
	line = ExplorationLineResult(
		rank_path=(2, 1), uci_moves=("d2d4",), san_moves=("d4",), final_fen="fen",
		score_cp=35, mate=None, depth=18, stage_depths=(16, 18), elapsed_ms=500,
		settings=EngineOptions(), complete=False, explanation="Engine returned 1 of 4 requested plies",
	)
	result = ExplorationResult("job", "branch-position", (line,), 4, False, requested_count=3, available_count=1)

	assert format_interaction_mode(InteractionMode.ANALYZE) == "Analyze mode."
	assert format_exploration_summary(result) == "Found 1 of the 3 requested lines."
	assert format_exploration_line(line) == (
		"Second choice: no move is available. White is slightly better."
	)
	assert format_exploration_request((2, 1), 4) == (
		"Looking 2 moves ahead for the second choice, then the first choice."
	)
	assert format_exploration_request((), 8, line_count=4) == "Calculating up to 4 engine lines, looking 4 moves ahead."


def test_continued_exploration_speech_names_the_move_it_continues_from() -> None:
	assert format_exploration_request((1, 2), 4, continued_from_ply=6) == (
		"Looking 2 moves ahead for the first choice, then the second choice. "
		"Continuing from move 6 of the current line."
	)
	assert format_exploration_request((), 8, line_count=2, continued_from_ply=3) == (
		"Calculating up to 2 engine lines, looking 4 moves ahead. Continuing from move 3 of the current line."
	)
	with pytest.raises(ValueError, match="positive move"):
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
	assert format_exploration_line(line, START) == "First choice: White pawn from e2 to e4. White is slightly better."


def test_exploration_failure_speech_distinguishes_stage_and_command_deadlines():
	stage = ExplorationResult("job", "source", (), 4, False, "stage_timeout")
	command = ExplorationResult("job", "source", (), 4, False, "overall_timeout")
	assert format_exploration_summary(stage) == "The engine could not finish calculating this line."
	assert format_exploration_summary(command) == (
		"The engine took too long. Try fewer lines or a shorter continuation."
	)
	assert format_exploration_request((1,), 1) == "Looking half a move ahead for the first choice."
