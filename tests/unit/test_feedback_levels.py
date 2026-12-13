"""Board feedback level resolution has one implementation."""

from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
	FeedbackKind,
	resolve_board_feedback_levels,
)


def test_board_feedback_defaults_to_a_normal_game_event() -> None:
	assert resolve_board_feedback_levels() == (
		AnnouncementCategory.GAME_EVENT,
		AnnouncementPriority.NORMAL,
	)


def test_feedback_kind_supplies_category_and_priority() -> None:
	assert resolve_board_feedback_levels(kind=FeedbackKind.USER_QUERY) == (
		AnnouncementCategory.USER_REQUESTED,
		AnnouncementPriority.USER_REQUESTED,
	)
	assert resolve_board_feedback_levels(kind=FeedbackKind.STATE_CHANGE) == (
		AnnouncementCategory.APPLICATION_STATE,
		AnnouncementPriority.NORMAL,
	)
	assert resolve_board_feedback_levels(kind=FeedbackKind.CRITICAL_RESULT) == (
		AnnouncementCategory.GAME_EVENT,
		AnnouncementPriority.CRITICAL,
	)


def test_explicit_category_or_priority_overrides_the_kind() -> None:
	category, priority = resolve_board_feedback_levels(
		category=AnnouncementCategory.BACKGROUND,
		kind=FeedbackKind.USER_QUERY,
	)
	assert category is AnnouncementCategory.BACKGROUND
	assert priority is AnnouncementPriority.USER_REQUESTED

	category, priority = resolve_board_feedback_levels(
		priority=AnnouncementPriority.CRITICAL,
		kind=FeedbackKind.BACKGROUND_PROGRESS,
	)
	assert category is AnnouncementCategory.BACKGROUND
	assert priority is AnnouncementPriority.CRITICAL
