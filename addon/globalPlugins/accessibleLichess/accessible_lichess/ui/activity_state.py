"""Explicit activity-to-workspace-page transitions.

Activity, interaction mode and position source are separate dimensions. This module
owns only the activity/page decision so the dialog does not encode the page list and
its validation in two places.
"""

from __future__ import annotations

from .navigation import Activity, WorkspacePage, workspace_page_for

__all__ = [
	"ActivityTransitionError",
	"resolve_activity_page",
	"shows_board",
	"workspace_pages",
]


class ActivityTransitionError(ValueError):
	"""Raised when an activity has no page in the current workspace."""


def workspace_pages(*, offline_only: bool) -> tuple[WorkspacePage, ...]:
	"""Return notebook pages in display order for this workspace composition."""
	if offline_only:
		return (WorkspacePage.OFFLINE, WorkspacePage.REVIEW_ANALYZE, WorkspacePage.SETTINGS)
	return (
		WorkspacePage.OFFLINE,
		WorkspacePage.ONLINE,
		WorkspacePage.REVIEW_ANALYZE,
		WorkspacePage.SETTINGS,
	)


def resolve_activity_page(
	activity: Activity,
	*,
	review_only: bool,
	offline_only: bool,
) -> WorkspacePage:
	"""Validate one activity transition and return the page it selects."""
	if review_only and activity is not Activity.REVIEW_ANALYZE:
		raise ActivityTransitionError("The review workspace only supports Review & Analyze")
	try:
		page = workspace_page_for(activity)
	except ValueError as error:
		raise ActivityTransitionError(str(error)) from error
	if page not in workspace_pages(offline_only=offline_only):
		if offline_only and page is WorkspacePage.ONLINE:
			raise ActivityTransitionError("Online activity is unavailable in the offline workspace")
		raise ActivityTransitionError(f"{activity.value} has no workspace page")
	return page


def shows_board(activity: Activity, *, has_position_source: bool = True) -> bool:
	"""Project board visibility from both the selected activity and its source."""
	if activity is Activity.SETTINGS:
		return False
	if activity is Activity.ONLINE:
		return has_position_source
	return True
