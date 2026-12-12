"""Project authoritative offline-session actions into native control state.

The session snapshot already decides which actions are valid. This module turns that
decision into labels and availability for the dialog, so the UI does not reimplement
game-state rules.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..sessions.models import SessionAction

__all__ = ["OfflineGameControls", "project_offline_game_controls"]


@dataclass(frozen=True)
class OfflineGameControls:
	game_action: str | None
	game_action_label: str
	game_action_enabled: bool
	resign_enabled: bool
	undo_enabled: bool
	claim_draw_enabled: bool
	retry_visible: bool
	save_enabled: bool


def project_offline_game_controls(
	*,
	actions: frozenset[SessionAction],
	analysis_only: bool,
	has_moves: bool = True,
	save_pending: bool = False,
) -> OfflineGameControls:
	"""Derive control labels and availability from one session action snapshot."""
	if SessionAction.PAUSE in actions:
		game_action, game_action_label = "pause", "Pause game"
	elif SessionAction.RESUME in actions:
		game_action, game_action_label = "resume", "Resume game"
	elif SessionAction.RESTART in actions:
		game_action, game_action_label = "restart", "Restart game"
	else:
		game_action, game_action_label = None, "Game action unavailable"
	return OfflineGameControls(
		game_action=game_action,
		game_action_label=game_action_label,
		game_action_enabled=game_action is not None,
		resign_enabled=SessionAction.RESIGN in actions and not analysis_only,
		undo_enabled=SessionAction.UNDO in actions,
		claim_draw_enabled=SessionAction.CLAIM_DRAW in actions and not analysis_only,
		retry_visible=SessionAction.RETRY_ENGINE in actions,
		save_enabled=not analysis_only and has_moves and not save_pending,
	)
