from __future__ import annotations

from ..application.sound_coordinator import SoundCoordinator
from ..application.sound_events import (
	FeedbackOrigin,
	NavigationDirection,
	SoundCue,
	SoundEvent,
)
from ..application.sound_preferences import SoundPreferencesStore
from ..chess_core.board import MoveRecord
from .sound_feedback import MoveFeedbackContext, plan_boundary_sound, plan_move_sounds


class SoundFeedbackService:
	"""Apply shared preferences and stable identities to the pure sound planner."""

	def __init__(self, coordinator: SoundCoordinator, preferences: SoundPreferencesStore):
		self._coordinator = coordinator
		self._preferences = preferences

	def moves(
		self,
		workspace_id: str,
		moves: tuple[MoveRecord, ...],
		*,
		origin: FeedbackOrigin,
		confirmed: bool = True,
		pinned: bool = False,
		direction: NavigationDirection | None = None,
		move_ids: tuple[str, ...] | None = None,
	) -> int:
		preferences = self._preferences.current()
		cues = plan_move_sounds(
			moves,
			MoveFeedbackContext(origin, confirmed, pinned, direction=direction),
			preferences,
		)
		identities = move_ids or tuple(str(index) for index in range(len(moves)))
		if len(identities) != len(moves):
			raise ValueError("Move identity count must match move count")
		if origin is FeedbackOrigin.CATCH_UP and cues:
			moves = moves[-1:]
			identities = identities[-1:]
		played = 0
		for identity, cue in zip(identities, cues):
			event = SoundEvent(
				f"{identity}:{cue.value}", workspace_id, cue, fallback_to_bundled=direction is not None,
			)
			played += self._coordinator.emit(event, preferences)
		return played

	def boundary(
		self,
		workspace_id: str,
		*,
		origin: FeedbackOrigin = FeedbackOrigin.ALERT,
		event_id: str,
	) -> bool:
		preferences = self._preferences.current()
		cue = plan_boundary_sound(origin, preferences)
		if cue is None:
			return False
		return self._coordinator.emit(
			SoundEvent(event_id, workspace_id, cue, fallback_to_bundled=True), preferences
		)

	def cue(self, workspace_id: str, cue: SoundCue, *, event_id: str) -> bool:
		preferences = self._preferences.current()
		if (
			cue in {SoundCue.GAME_COMPLETED, SoundCue.VICTORY, SoundCue.DEFEAT, SoundCue.DRAW}
			and not preferences.play_results
		):
			return False
		if cue is SoundCue.LOW_TIME and not preferences.play_low_time:
			return False
		return self._coordinator.emit(SoundEvent(event_id, workspace_id, cue), preferences)

	def cancel_workspace(self, workspace_id: str) -> None:
		self._coordinator.cancel_workspace(workspace_id)
