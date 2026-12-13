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

from uuid import uuid4

from ..engine.models import (
	AnalysisRequest,
	AnalysisRequestOrigin,
	AnalysisResult,
	AnalysisStatus,
	EngineAnnouncementMode,
	EngineAnnouncementPolicy,
	EngineAnnouncementTrigger,
)
from .engine_feedback import EngineFeedbackPresenter, variation_by_rank

__all__ = [
	"ANNOUNCEMENT_MODE_LABELS",
	"ANNOUNCEMENT_TRIGGER_LABELS",
	"EngineAnnouncementPlanner",
	"ExplicitQueryAnnouncementTracker",
	"ExplicitQuerySpeechSession",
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
		self._automatic_speech_suppressed = False

	@property
	def policy(self) -> EngineAnnouncementPolicy:
		return self._policy

	def update_policy(self, policy: EngineAnnouncementPolicy | None) -> None:
		if policy is not None:
			self._policy = EngineAnnouncementPolicy(policy.mode, policy.trigger)

	def reset(self) -> None:
		"""Forget the last announced position, e.g. when the source changes."""
		self._last_position = None

	def suppress_automatic_speech(self, suppressed: bool) -> None:
		"""Keep automatic speech quiet while a history move is being presented."""
		if not isinstance(suppressed, bool):
			raise TypeError("Automatic speech suppression must be boolean")
		self._automatic_speech_suppressed = suppressed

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

	def announcement_for_origin(
		self,
		origin: AnalysisRequestOrigin,
		result: AnalysisResult,
		presenter: EngineFeedbackPresenter,
	) -> str | None:
		"""Plan unsolicited speech only for automatic work."""
		if (
			self._automatic_speech_suppressed
			or origin is not AnalysisRequestOrigin.AUTOMATIC
			or result.status is not AnalysisStatus.COMPLETE
		):
			return None
		return self.announcement(result, presenter)


class ExplicitQueryAnnouncementTracker:
	"""Limit one explicit query to its first interim and its changed final answer.

	A progressive UCI search can publish several provisional results before its
	final result. Keep the first provisional wording for each active explicit
	query. Later interim updates stay quiet; a final result is
	spoken only when it adds different information. This tracker is intentionally
	separate from automatic announcement preferences: a user query is always
	answered, including when automatic speech is off.
	"""

	def __init__(self) -> None:
		self._provisional: dict[str, str] = {}
		self._final: dict[str, str] = {}

	def reset(self) -> None:
		"""Forget updates when a query is abandoned or the source changes."""
		self._provisional.clear()
		self._final.clear()

	def announcement(
		self,
		action: str,
		result: AnalysisResult,
		presenter: EngineFeedbackPresenter,
	) -> str | None:
		"""Return a single useful update for an explicit evaluation/candidate query."""
		if result.status is AnalysisStatus.PROVISIONAL and not result.variations:
			return None
		if action == "evaluation":
			content = (
				presenter.evaluation(result.variations[0], explicit=True)
				if result.variations else "Evaluation unavailable."
			)
		elif action.startswith(("best_move:", "best_move_only:")):
			move_only = action.startswith("best_move_only:")
			try:
				rank = int(action.split(":", 1)[1])
			except (ValueError, IndexError):
				return None
			variation = variation_by_rank(result.variations, rank)
			if variation is None:
				if result.status is AnalysisStatus.PROVISIONAL:
					return None
				content = (
					"No candidate move is available for this position; "
					f"choice {rank} is unavailable."
					if not result.variations
					else f"Only {len(result.variations)} candidate moves are available for this position; "
					f"choice {rank} is unavailable."
				)
			elif not variation.san_moves:
				content = f"Choice {rank} is unavailable."
			elif move_only:
				content = presenter.best_move_only(variation, result.fen)
			else:
				content = presenter.candidate_summary(variation, result.fen)
		elif action.startswith("best:"):
			try:
				rank = int(action.split(":", 1)[1])
			except (ValueError, IndexError):
				return None
			variation = variation_by_rank(result.variations, rank)
			if variation is None:
				if result.status is AnalysisStatus.PROVISIONAL:
					return None
				content = f"Choice {rank} is unavailable."
			else:
				content = presenter.best_move(variation, result.fen)
		else:
			return None

		if result.status is AnalysisStatus.PROVISIONAL:
			if action in self._provisional:
				return None
			self._provisional[action] = content
			return f"Preliminary. {content}"
		if result.status is not AnalysisStatus.COMPLETE:
			return None
		if action in self._final and self._final[action] == content:
			return None
		self._final[action] = content
		if self._provisional.get(action) == content:
			return None
		return content


class ExplicitQuerySpeechSession:
	"""Own the speech lifecycle for one user-requested engine answer.

	A session is bound to an ``AnalysisRequest`` id and exact target. It speaks
	at most one preliminary answer and exactly one terminal answer. If the final
	answer matches the preliminary wording, the terminal message confirms that
	completion without repeating the evaluation or move.
	"""

	def __init__(self, action: str) -> None:
		if not action:
			raise ValueError("An explicit query action is required")
		self.action = action
		self.session_id = uuid4().hex
		self.request_id: str | None = None
		self.position_id: str | None = None
		self.fen: str | None = None
		self.preliminary_content: str | None = None
		self.terminal = False

	def bind_request(self, request: AnalysisRequest) -> None:
		"""Bind to the query identity and target selected by the analysis owner."""
		self.request_id = request.request_id
		self.position_id = request.target.position_id
		self.fen = request.target.fen

	def bind_result(self, result: AnalysisResult) -> None:
		"""Bind a cache answer that did not require starting an engine request."""
		if self.position_id is None:
			self.position_id = result.position_id
		if self.fen is None:
			self.fen = result.fen

	def matches(self, result: AnalysisResult, request_id: str | None = None) -> bool:
		"""Reject callbacks from another explicit request or target position."""
		return (
			(self.request_id is None or request_id is None or request_id == self.request_id)
			and (self.position_id is None or result.position_id == self.position_id)
			and (self.fen is None or result.fen == self.fen)
		)

	def update(
		self,
		result: AnalysisResult,
		presenter: EngineFeedbackPresenter,
		*,
		request_id: str | None = None,
	) -> str | None:
		"""Return the one useful interim or terminal message for this query."""
		if self.terminal or not self.matches(result, request_id):
			return None
		self.bind_result(result)
		if result.status not in {AnalysisStatus.PROVISIONAL, AnalysisStatus.COMPLETE}:
			self.terminal = True
			return None

		content = self._content(result, presenter)
		if result.status is AnalysisStatus.PROVISIONAL:
			if self.preliminary_content is not None or not result.variations or not content:
				return None
			self.preliminary_content = content
			return f"Preliminary. {content}"

		self.terminal = True
		if self.preliminary_content == content:
			return self._confirmation()
		return content

	def cancel(self) -> None:
		"""Make later callbacks from a superseded request silent."""
		self.terminal = True

	def _content(self, result: AnalysisResult, presenter: EngineFeedbackPresenter) -> str:
		if self.action == "evaluation":
			return (
				presenter.evaluation(result.variations[0], explicit=True)
				if result.variations else "Evaluation unavailable."
			)
		if self.action.startswith(("best_move:", "best_move_only:", "best:")):
			prefix, rank_text = self.action.split(":", 1)
			try:
				rank = int(rank_text)
			except ValueError:
				return "The requested engine choice is unavailable."
			variation = variation_by_rank(result.variations, rank)
			if variation is None:
				if result.status is AnalysisStatus.PROVISIONAL:
					return ""
				if not result.variations and rank == 1:
					return "No best move is available for this position."
				if result.variations:
					return f"Only {len(result.variations)} candidate moves are available. Choice {rank} is unavailable."
				return f"No candidate moves are available for choice {rank}."
			if prefix == "best":
				return presenter.best_move(variation, result.fen)
			if not variation.san_moves:
				return f"Choice {rank} is unavailable."
			if prefix == "best_move_only":
				return presenter.best_move_only(variation, result.fen)
			return presenter.candidate_summary(variation, result.fen)
		return "The requested engine answer is unavailable."

	def _confirmation(self) -> str:
		if self.action == "evaluation":
			return "Final evaluation confirms the preliminary result."
		return "Final engine result confirms the preliminary choice."
