"""Decide whether a completed engine result is spoken unasked, and in what shape.

:class:`EngineFeedbackPresenter` owns the wording of one line. This module owns
the policy above it: the saved mode (off, best move only, evaluation and best
move, or the full line) and the trigger (every completed result, or once per
analysed position). Both board workspaces ask the planner before speaking, so
the automatic speech rule cannot drift between the offline board and a watched
game.

Explicit requests never come here: pressing the evaluation, best-move or
candidate keys always speaks what was asked for, whatever the policy says.
"""

from __future__ import annotations

from ..engine.models import (
	AnalysisResult,
	EngineAnnouncementMode,
	EngineAnnouncementPolicy,
	EngineAnnouncementTrigger,
)
from .engine_feedback import EngineFeedbackPresenter

__all__ = [
	"ANNOUNCEMENT_MODE_LABELS",
	"ANNOUNCEMENT_TRIGGER_LABELS",
	"EngineAnnouncementPlanner",
	"announcement_mode_from_label",
	"announcement_trigger_from_label",
	"describe_announcement_policy",
]

#: Labels offered by the settings controls, in ``EngineAnnouncementMode`` order.
ANNOUNCEMENT_MODE_LABELS: tuple[tuple[EngineAnnouncementMode, str], ...] = (
	(EngineAnnouncementMode.OFF, "Off, speak only when asked"),
	(EngineAnnouncementMode.BEST_MOVE, "Best move only"),
	(EngineAnnouncementMode.EVALUATION, "Evaluation and best move"),
	(EngineAnnouncementMode.LINE, "Full line"),
)

ANNOUNCEMENT_TRIGGER_LABELS: tuple[tuple[EngineAnnouncementTrigger, str], ...] = (
	(EngineAnnouncementTrigger.EVERY_RESULT, "Every completed analysis"),
	(EngineAnnouncementTrigger.POSITION_CHANGE, "Only when the position changes"),
)

_SPOKEN_MODES = {
	EngineAnnouncementMode.OFF: "off",
	EngineAnnouncementMode.BEST_MOVE: "best move only",
	EngineAnnouncementMode.EVALUATION: "evaluation and best move",
	EngineAnnouncementMode.LINE: "full line",
}

_SPOKEN_TRIGGERS = {
	EngineAnnouncementTrigger.EVERY_RESULT: "after every completed analysis",
	EngineAnnouncementTrigger.POSITION_CHANGE: "once per position",
}


def describe_announcement_policy(policy: EngineAnnouncementPolicy) -> str:
	"""Read the saved policy back in one sentence for the settings read-back."""
	policy = EngineAnnouncementPolicy(policy.mode, policy.trigger)
	mode = _SPOKEN_MODES[policy.mode]
	if policy.mode is EngineAnnouncementMode.OFF:
		return "Engine announcements are off; results speak only when you ask."
	return (
		f"Engine announcements: {mode}, {_SPOKEN_TRIGGERS[policy.trigger]}."
	)


def announcement_mode_from_label(label: str) -> EngineAnnouncementMode:
	for mode, text in ANNOUNCEMENT_MODE_LABELS:
		if text == label:
			return mode
	raise ValueError(f"Unknown engine announcement mode: {label}")


def announcement_trigger_from_label(label: str) -> EngineAnnouncementTrigger:
	for trigger, text in ANNOUNCEMENT_TRIGGER_LABELS:
		if text == label:
			return trigger
	raise ValueError(f"Unknown engine announcement trigger: {label}")


class EngineAnnouncementPlanner:
	"""Turn a policy into the text of one automatic announcement, or ``None``.

	The planner remembers the last position it announced so the
	position-change trigger can stay silent when the engine re-reports the same
	position. It holds no state the caller must persist; a workspace owns one
	instance for its lifetime.
	"""

	def __init__(self, policy: EngineAnnouncementPolicy | None = None) -> None:
		self._policy = policy or EngineAnnouncementPolicy()
		self._last_position: str | None = None

	@property
	def policy(self) -> EngineAnnouncementPolicy:
		return self._policy

	def update_policy(self, policy: EngineAnnouncementPolicy | None) -> None:
		if policy is not None:
			self._policy = EngineAnnouncementPolicy(policy.mode, policy.trigger)

	def reset(self) -> None:
		"""Forget the last announced position, e.g. when the source changes."""
		self._last_position = None

	def announcement(self, result: AnalysisResult, presenter: EngineFeedbackPresenter) -> str | None:
		"""Text to speak for this automatic result, or ``None`` for silence."""
		policy = self._policy
		if not policy.speaks:
			return None
		position = result.position_id or result.fen
		if (
			policy.speaks_once_per_position
			and position is not None
			and position == self._last_position
		):
			return None
		if position is not None:
			self._last_position = position
		if not result.variations:
			return "Analysis complete, but the engine returned no candidate line."
		first = result.variations[0]
		if policy.mode is EngineAnnouncementMode.BEST_MOVE:
			return f"Analysis complete. {presenter.best_move_only(first, result.fen)}"
		if policy.mode is EngineAnnouncementMode.EVALUATION:
			return f"Analysis complete. {presenter.evaluation_summary(first, result.fen)}"
		return f"Analysis complete. {presenter.variation(first, result.fen)}"
