from __future__ import annotations

from dataclasses import dataclass

from ..application.sound_events import FeedbackOrigin, SoundCue, SoundPreferences
from ..chess_core.board import MoveRecord


@dataclass(frozen=True)
class MoveFeedbackContext:
	origin: FeedbackOrigin
	confirmed: bool = True
	pinned: bool = False

	def __post_init__(self) -> None:
		object.__setattr__(self, "origin", FeedbackOrigin(self.origin))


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
	if context.origin in {FeedbackOrigin.LIVE, FeedbackOrigin.ENGINE_MOVE, FeedbackOrigin.CATCH_UP}:
		allowed = True
	elif context.origin is FeedbackOrigin.HYPOTHETICAL:
		allowed = preferences.play_hypothetical
	elif context.origin is FeedbackOrigin.HISTORY:
		allowed = preferences.play_history
	elif context.origin is FeedbackOrigin.VARIATION:
		allowed = preferences.play_variations
	elif context.origin is FeedbackOrigin.RESULT:
		allowed = preferences.play_results
	elif context.origin is FeedbackOrigin.ALERT:
		allowed = preferences.play_low_time
	else:
		allowed = True
	if not allowed:
		return ()
	selected_moves = moves[-1:] if context.origin is FeedbackOrigin.CATCH_UP else moves
	return tuple(_cue_for_move(move) for move in selected_moves)


def _cue_for_move(move: MoveRecord) -> SoundCue:
	"""Apply one cue precedence rule: capture, check, promotion, castling, ordinary move."""
	if move.capture:
		return SoundCue.CAPTURE
	if move.check or move.checkmate:
		return SoundCue.CHECK
	if move.promotion is not None:
		return SoundCue.PROMOTION
	if move.castling is not None:
		return SoundCue.CASTLE
	return SoundCue.MOVE
