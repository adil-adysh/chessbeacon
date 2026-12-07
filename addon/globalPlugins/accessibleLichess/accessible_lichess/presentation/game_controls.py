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
	pause_label: str
	pause_enabled: bool
	resign_enabled: bool
	undo_enabled: bool
	claim_draw_enabled: bool
	restart_enabled: bool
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
	return OfflineGameControls(
		pause_label="Resume" if SessionAction.RESUME in actions else "Pause",
		pause_enabled=SessionAction.PAUSE in actions or SessionAction.RESUME in actions,
		resign_enabled=SessionAction.RESIGN in actions and not analysis_only,
		undo_enabled=SessionAction.UNDO in actions,
		claim_draw_enabled=SessionAction.CLAIM_DRAW in actions and not analysis_only,
		restart_enabled=SessionAction.RESTART in actions,
		retry_visible=SessionAction.RETRY_ENGINE in actions,
		save_enabled=not analysis_only and has_moves and not save_pending,
	)
