"""Speech and sound policy shared by the two spectator feeds."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..application.sound_events import FeedbackOrigin
from .speech import AnnouncementCategory


class SpectatorLiveView(StrEnum):
	"""How the viewer is displaying the game, independent of stream progress."""

	LIVE_BOARD = "live_board"
	HISTORY = "history"
	ANALYSIS = "analysis"
	ENGINE_PREVIEW = "engine_preview"

	@property
	def reports_while_detached(self) -> bool:
		return self in {self.ANALYSIS, self.ENGINE_PREVIEW}

	def sound_origin(self, move_count: int, *, reconnected: bool = False) -> FeedbackOrigin | None:
		"""Choose the sound policy for an already validated batch of moves."""
		if move_count == 0 or self is self.HISTORY:
			return None
		if reconnected or (self.reports_while_detached and move_count > 1):
			return FeedbackOrigin.CATCH_UP
		return FeedbackOrigin.LIVE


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
	view: SpectatorLiveView,
	reconnected: bool = False,
	move_text: str | None = None,
	source_prefix: str = "spectator",
	starting_turn: str = "white",
) -> SpectatorLiveAnnouncement | None:
	"""Return at most one concise announcement for a live spectator/broadcast update.

	- Initial loads (`previous_turns is None`) are handled by the caller.
	- View mode suppresses unsolicited moves during plain history review.
	- Analyze mode and open engine previews announce the latest move while detached.
	- Repeated or metadata-only updates (`ply_delta <= 0` or unchanged position) are suppressed.
	- Single-ply updates on a synchronized stream announce the single move.
	- View-mode reconnects and multi-ply catch-up announce one concise latest confirmed position.
	  Analyze mode speaks only the latest confirmed move for those same batches.
	"""
	if previous_turns is None or view is SpectatorLiveView.HISTORY:
		return None

	ply_delta = current_turns - previous_turns
	if ply_delta <= 0 or current_fen == previous_fen:
		return None

	if (reconnected or ply_delta > 1) and not view.reports_while_detached:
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
	prefix = "Live game. " if view is SpectatorLiveView.ENGINE_PREVIEW else ""
	return SpectatorLiveAnnouncement(
		text=f"{prefix}{color} played {move_text}.",
		category=AnnouncementCategory.GAME_EVENT,
		event_id=f"{source_prefix}-move:{game_id}:{revision}",
	)
