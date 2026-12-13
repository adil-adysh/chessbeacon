"""Escape has one precedence in every board workspace."""

from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.application.escape_behavior import (
	EscapeAction,
	resolve_escape_action,
)


def test_escape_returns_from_an_open_engine_line_first() -> None:
	assert resolve_escape_action(
		line_preview_open=True,
		analyze_mode=True,
		analysis_branch_active=True,
	) is EscapeAction.RETURN_FROM_LINE


def test_escape_leaves_an_analysis_branch_in_analyze_mode() -> None:
	assert resolve_escape_action(
		line_preview_open=False,
		analyze_mode=True,
		analysis_branch_active=True,
	) is EscapeAction.LEAVE_ANALYZE_BRANCH


def test_escape_leaves_the_activity_from_view_or_without_a_branch() -> None:
	assert resolve_escape_action(
		line_preview_open=False,
		analyze_mode=False,
		analysis_branch_active=True,
	) is EscapeAction.LEAVE_ACTIVITY
	assert resolve_escape_action(
		line_preview_open=False,
		analyze_mode=True,
		analysis_branch_active=False,
	) is EscapeAction.LEAVE_ACTIVITY
	assert resolve_escape_action(
		line_preview_open=False,
		analyze_mode=False,
		analysis_branch_active=False,
	) is EscapeAction.LEAVE_ACTIVITY


def test_settings_leave_immediately_even_with_a_stale_preview_flag() -> None:
	assert resolve_escape_action(
		line_preview_open=True,
		analyze_mode=True,
		analysis_branch_active=True,
		leave_immediately=True,
	) is EscapeAction.LEAVE_ACTIVITY


def test_escape_actions_map_to_the_existing_semantic_commands() -> None:
	assert EscapeAction.RETURN_FROM_LINE.value == "analysis_return_line"
	assert EscapeAction.LEAVE_ANALYZE_BRANCH.value == "analysis_back"
