"""One Escape decision shared by every board workspace.

Escape means "step back one layer": leave a temporary engine line, leave Analyze
for the source view, or leave the activity. The precedence is identical in the
main workspace and the spectator viewer; only what "leave the activity" does
(return to the menu versus close the modal) differs.
"""

from __future__ import annotations

from enum import StrEnum


class EscapeAction(StrEnum):
	RETURN_FROM_LINE = "analysis_return_line"
	LEAVE_ANALYZE_BRANCH = "analysis_back"
	LEAVE_ACTIVITY = "leave_activity"


def resolve_escape_action(
	*,
	line_preview_open: bool,
	analyze_mode: bool,
	analysis_branch_active: bool,
	leave_immediately: bool = False,
) -> EscapeAction:
	"""Resolve Escape's one semantic meaning for the current workspace state."""
	if leave_immediately:
		# Settings has no board layer to step out of; Escape returns to the menu.
		return EscapeAction.LEAVE_ACTIVITY
	if line_preview_open:
		return EscapeAction.RETURN_FROM_LINE
	if analyze_mode and analysis_branch_active:
		return EscapeAction.LEAVE_ANALYZE_BRANCH
	return EscapeAction.LEAVE_ACTIVITY
