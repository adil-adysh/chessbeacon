from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.presentation.connection_status import (
	plan_account_connection_announcement,
	plan_game_connection_announcement,
	plan_pgn_export_message,
	plan_spectator_connection_announcement,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
)


@pytest.mark.parametrize(
	("previous", "current", "reason", "expected"),
	[
		("connected", "reconnecting", None, "Lichess account stream disconnected. Reconnecting."),
		("reconnecting", "connected", None, "Lichess account stream reconnected."),
		("reconnecting", "failed", "authentication", "Lichess sign-in is no longer valid."),
		("reconnecting", "failed", "permission", "Lichess refused access"),
		("reconnecting", "failed", None, "could not reconnect"),
		("connecting", "connected", None, None),
		("failed", "failed", None, None),
	],
)
def test_account_connection_announcement_plan(previous, current, reason, expected) -> None:
	announcement = plan_account_connection_announcement(previous, current, terminal_reason=reason)
	if expected is None:
		assert announcement is None
		return
	assert announcement is not None
	assert expected in announcement.text
	assert announcement.category is AnnouncementCategory.APPLICATION_STATE
	assert announcement.event_id == "account-connection"


@pytest.mark.parametrize(
	("previous", "current", "reason", "expected"),
	[
		("playing", "reconnecting", None, "Game connection lost."),
		("reconnecting", "playing", None, "Game connection restored."),
		("reconnecting", "error", "authentication", "sign-in is no longer valid"),
		("reconnecting", "error", "not_found", "no longer available"),
		("reconnecting", "error", "protocol", "unsupported update"),
		("reconnecting", "error", None, "Could not reconnect"),
		("disconnected", "playing", None, None),
	],
)
def test_game_connection_announcement_plan(previous, current, reason, expected) -> None:
	announcement = plan_game_connection_announcement(previous, current, terminal_reason=reason)
	if expected is None:
		assert announcement is None
		return
	assert announcement is not None
	assert expected in announcement.text
	assert announcement.event_id == "game-connection"


@pytest.mark.parametrize(
	("previous", "current", "synchronized", "announced_sync", "reason", "expected", "priority"),
	[
		(
			"connected",
			"reconnecting",
			False,
			False,
			None,
			"Connection lost. Reconnecting.",
			AnnouncementPriority.NORMAL,
		),
		(
			"reconnecting",
			"connected",
			False,
			False,
			None,
			"Connected. Waiting for the first confirmed position.",
			AnnouncementPriority.NORMAL,
		),
		(
			"reconnecting",
			"connected",
			True,
			False,
			None,
			"Connected. Game position synchronized.",
			AnnouncementPriority.NORMAL,
		),
		("reconnecting", "connected", True, True, None, None, None),
		(
			"connected",
			"ended",
			False,
			False,
			None,
			"Game finished.",
			AnnouncementPriority.CRITICAL,
		),
		(
			"connected",
			"failed",
			False,
			False,
			"not_found",
			"not found",
			AnnouncementPriority.CRITICAL,
		),
		(
			"connected",
			"failed",
			False,
			False,
			"protocol",
			"unsupported update",
			AnnouncementPriority.CRITICAL,
		),
	],
)
def test_spectator_connection_announcement_plan(
	previous, current, synchronized, announced_sync, reason, expected, priority
) -> None:
	announcement = plan_spectator_connection_announcement(
		previous,
		current,
		synchronized=synchronized,
		terminal_reason=reason,
		announced_sync=announced_sync,
	)
	if expected is None:
		assert announcement is None
		return
	assert announcement is not None
	assert expected in announcement.text
	assert announcement.priority is priority


def test_pgn_export_message_plan() -> None:
	assert plan_pgn_export_message(saved=True) == "PGN saved."
	assert "Unable to save" in plan_pgn_export_message(saved=False)
	assert "changed while it was being saved" in plan_pgn_export_message(saved=False, superseded=True)
