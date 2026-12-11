from __future__ import annotations

from dataclasses import dataclass

from ..application.sound_events import (
	FeedbackOrigin,
	NavigationDirection,
	SoundCue,
	SoundPreferences,
)
from ..chess_core.board import MoveRecord

_BACKWARD_CUES: dict[SoundCue, SoundCue] = {
	SoundCue.MOVE: SoundCue.MOVE_BACK,
	SoundCue.CAPTURE: SoundCue.CAPTURE_BACK,
	SoundCue.CASTLE: SoundCue.CASTLE_BACK,
	SoundCue.PROMOTION: SoundCue.PROMOTION_BACK,
	SoundCue.CHECK: SoundCue.CHECK_BACK,
}


@dataclass(frozen=True)
class MoveFeedbackContext:
	origin: FeedbackOrigin
	confirmed: bool = True
	pinned: bool = False
	direction: NavigationDirection | None = None

	def __post_init__(self) -> None:
		object.__setattr__(self, "origin", FeedbackOrigin(self.origin))
		if self.direction is not None:
			object.__setattr__(self, "direction", NavigationDirection(self.direction))


def plan_move_sounds(
	moves: tuple[MoveRecord, ...],
	context: MoveFeedbackContext,
	preferences: SoundPreferences,
) -> tuple[SoundCue, ...]:
	"""Plan semantic cues for validated moves without speaking or playing audio."""
	if not moves or not preferences.enabled:
		return ()
	if context.origin in {FeedbackOrigin.LIVE, FeedbackOrigin.CATCH_UP} and (
		not context.confirmed or context.pinned
	):
		return ()
	if not _origin_allowed(context.origin, preferences):
		return ()
	selected_moves = moves[-1:] if context.origin is FeedbackOrigin.CATCH_UP else moves
	return tuple(_cue_for_move(move, direction=context.direction) for move in selected_moves)


def plan_boundary_sound(
	origin: FeedbackOrigin,
	preferences: SoundPreferences,
) -> SoundCue | None:
	"""Plan a boundary cue when navigation or board focus reaches an edge."""
	if not preferences.enabled or preferences.volume == 0:
		return None
	if not _origin_allowed(FeedbackOrigin(origin), preferences):
		return None
	return SoundCue.BOUNDARY


def _origin_allowed(origin: FeedbackOrigin, preferences: SoundPreferences) -> bool:
	if origin in {FeedbackOrigin.LIVE, FeedbackOrigin.ENGINE_MOVE, FeedbackOrigin.CATCH_UP}:
		return True
	if origin is FeedbackOrigin.HYPOTHETICAL:
		return preferences.play_hypothetical
	if origin is FeedbackOrigin.HISTORY:
		return preferences.play_history
	if origin is FeedbackOrigin.VARIATION:
		return preferences.play_variations
	if origin is FeedbackOrigin.RESULT:
		return preferences.play_results
	if origin is FeedbackOrigin.ALERT:
		return preferences.play_low_time
	return True


def _cue_for_move(
	move: MoveRecord,
	*,
	direction: NavigationDirection | None = None,
) -> SoundCue:
	"""Apply one cue precedence rule: capture, check, promotion, castling, ordinary move."""
	if move.capture:
		cue = SoundCue.CAPTURE
	elif move.check or move.checkmate:
		cue = SoundCue.CHECK
	elif move.promotion is not None:
		cue = SoundCue.PROMOTION
	elif move.castling is not None:
		cue = SoundCue.CASTLE
	else:
		cue = SoundCue.MOVE
	if direction is NavigationDirection.BACKWARD:
		return _BACKWARD_CUES[cue]
	return cue
