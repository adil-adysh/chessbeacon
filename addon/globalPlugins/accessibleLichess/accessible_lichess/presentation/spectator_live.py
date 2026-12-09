"""Pure planning helpers for live spectator and broadcast speech announcements."""

from __future__ import annotations

from dataclasses import dataclass

from .speech import AnnouncementCategory


@dataclass(frozen=True)
class SpectatorLiveAnnouncement:
	"""Planned speech announcement for a live spectator or broadcast update."""

	text: str
	category: AnnouncementCategory
	event_id: str


def plan_spectator_live_announcement(
	*,
	game_id: str,
	revision: int | str,
	previous_turns: int | None,
	previous_fen: str | None,
	current_turns: int,
	current_fen: str,
	current_move_number: int,
	following_live: bool,
	analysis_mode: bool = False,
	reconnected: bool = False,
	move_text: str | None = None,
	source_prefix: str = "spectator",
	starting_turn: str = "white",
) -> SpectatorLiveAnnouncement | None:
	"""Return at most one concise announcement for a live spectator/broadcast update.

	- Initial loads (`previous_turns is None`) are handled by the caller.
	- Historical review and preview modes suppress all unsolicited move speech.
	- Analyze mode announces the latest move even when it is reviewing a separate branch.
	- Repeated or metadata-only updates (`ply_delta <= 0` or unchanged position) are suppressed.
	- Single-ply updates on a synchronized stream announce the single move.
	- View-mode reconnects and multi-ply catch-up announce one concise latest confirmed position.
	  Analyze mode speaks only the latest confirmed move for those same batches.
	"""
	if previous_turns is None or (not following_live and not analysis_mode):
		return None

	ply_delta = current_turns - previous_turns
	if ply_delta <= 0 or current_fen == previous_fen:
		return None

	if (reconnected or ply_delta > 1) and not analysis_mode:
		prefix = "Synchronized. " if reconnected else ""
		return SpectatorLiveAnnouncement(
			text=f"{prefix}Latest confirmed position: move {current_move_number}.",
			category=AnnouncementCategory.APPLICATION_STATE,
			event_id=f"{source_prefix}-sync:{game_id}:{revision}",
		)

	if not move_text:
		return None

	first_color = starting_turn.casefold() if starting_turn.casefold() in {"white", "black"} else "white"
	color = first_color.title() if current_turns % 2 else ("Black" if first_color == "white" else "White")
	return SpectatorLiveAnnouncement(
		text=f"{color} played {move_text}.",
		category=AnnouncementCategory.GAME_EVENT,
		event_id=f"{source_prefix}-move:{game_id}:{revision}",
	)
