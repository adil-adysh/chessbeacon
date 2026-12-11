"""Speech and sound policy shared by the two spectator feeds."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..application.sound_events import FeedbackOrigin
from ..chess_core.board import MoveRecord
from .move_speech import describe_move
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
	view: SpectatorLiveView,
	moves: tuple[MoveRecord, ...],
	latest_move_number: int | None = None,
	reconnected: bool = False,
	describe_moves: bool = False,
	source_prefix: str = "spectator",
) -> SpectatorLiveAnnouncement | None:
	"""Speak every verified move in order as one NVDA utterance."""
	if view is SpectatorLiveView.HISTORY:
		return None
	if moves:
		prefix = "Live game. " if view is SpectatorLiveView.ENGINE_PREVIEW else ""
		moves_text = " ".join(
			f"{move.color.capitalize()} played {describe_move(move) if describe_moves else move.san}."
			for move in moves
		)
		return SpectatorLiveAnnouncement(
			text=prefix + moves_text,
			category=AnnouncementCategory.GAME_EVENT,
			event_id=f"{source_prefix}-move:{game_id}:{revision}",
		)
	if view is not SpectatorLiveView.LIVE_BOARD or latest_move_number is None:
		return None
	# A position can be confirmed even when the feed cannot prove the intervening moves.
	prefix = "Synchronized. " if reconnected else ""
	return SpectatorLiveAnnouncement(
		text=f"{prefix}Latest confirmed position: move {latest_move_number}.",
		category=AnnouncementCategory.APPLICATION_STATE,
		event_id=f"{source_prefix}-sync:{game_id}:{revision}",
	)
