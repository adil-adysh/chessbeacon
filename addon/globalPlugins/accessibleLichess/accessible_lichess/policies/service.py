from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

from ..application.diagnostics import DiagnosticEvent, DiagnosticKind, DiagnosticSink, record_diagnostic
from .capabilities import (
	Capability,
	GameContext,
	PolicyAction,
	PolicyError,
	PolicyReasonCode,
	capability_allowed,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AccountActivitySnapshot:
	active_game_ids: frozenset[str]
	relevant: bool
	authoritative: bool
	revision: int


def encode_protected_account_marker(activity: AccountActivitySnapshot) -> str | None:
	"""Serialize protected state so unknown activity survives a process restart."""
	active_game_ids = PolicyService._validated_ids(activity.active_game_ids)
	if active_game_ids:
		return ",".join(sorted(active_game_ids))
	if activity.relevant and not activity.authoritative:
		return UNKNOWN_ACCOUNT_ACTIVITY_MARKER
	return None


def decode_protected_account_marker(value: str | None) -> AccountActivitySnapshot:
	"""Restore saved IDs as relevant but unconfirmed; no marker means never connected."""
	if value is None:
		return AccountActivitySnapshot(frozenset(), False, True, 0)
	if value == UNKNOWN_ACCOUNT_ACTIVITY_MARKER:
		return AccountActivitySnapshot(frozenset(), True, False, 0)
	ids = set(value.split(",")) if value else set()
	if any(not isinstance(game_id, str) or not game_id for game_id in ids):
		raise ValueError("active game marker contains an empty game id")
	return AccountActivitySnapshot(frozenset(ids), True, False, 0)


def protected_marker_revision_is_current(
	activity: AccountActivitySnapshot,
	saved_revision: int | None,
) -> bool:
	"""Return whether the saved marker represents this account-activity revision."""
	return saved_revision is not None and saved_revision == activity.revision


@dataclass(frozen=True)
class PolicyRequest:
	action: PolicyAction
	context: GameContext
	source_capabilities: frozenset[Capability]
	capability: Capability | None = None
	position_writable: bool = True
	authorization_fresh: bool = True

	def __post_init__(self) -> None:
		object.__setattr__(self, "action", PolicyAction(self.action))
		object.__setattr__(self, "context", GameContext(self.context))
		object.__setattr__(
			self,
			"source_capabilities",
			frozenset(Capability(capability) for capability in self.source_capabilities),
		)
		if self.capability is not None:
			object.__setattr__(self, "capability", Capability(self.capability))
		if self.action is PolicyAction.CAPABILITY_ACCESS and self.capability is None:
			raise ValueError("Capability access requests must name a capability")


@dataclass(frozen=True)
class PolicyDecision:
	allowed: bool
	reason_code: PolicyReasonCode | None
	explanation: str
	policy_revision: int


_ASSISTANCE_CAPABILITIES = frozenset(
	{
		Capability.ENGINE_RECOMMENDATIONS,
		Capability.AI_MOVE_SUGGESTIONS,
		Capability.EXTERNAL_EVALUATIONS,
	}
)

_ENGINE_ACTIONS = frozenset(
	{
		PolicyAction.ENGINE_ANALYSIS,
		PolicyAction.ANALYSIS_MUTATION,
		PolicyAction.ENGINE_RESULT_PRESENTATION,
	}
)

UNKNOWN_ACCOUNT_ACTIVITY_MARKER = "__unknown_account_activity__"

_EXPLANATIONS = {
	PolicyReasonCode.SOURCE_CAPABILITY_UNAVAILABLE: "This source does not allow that action.",
	PolicyReasonCode.CORRESPONDENCE_RESTRICTED: "Engine assistance is disabled during correspondence games.",
	PolicyReasonCode.CONTEXT_RESTRICTED: "Analyze mode or engine assistance is unavailable in this game context.",
	PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME: (
		"This analysis action is restricted while your account has an active competitive game."
	),
	PolicyReasonCode.ACCOUNT_ACTIVITY_UNKNOWN: (
		"Lichess account activity is not confirmed. Refresh your games before using this analysis action."
	),
	PolicyReasonCode.POSITION_NOT_WRITABLE: "The current position does not accept moves.",
	PolicyReasonCode.AUTHORIZATION_STALE: "The source authorization is no longer current.",
	PolicyReasonCode.INTERACTION_MODE_RESTRICTED: "Real moves can be submitted only in Play mode.",
}


class PolicyService:
	"""Central authorization authority for source actions and account-wide activity."""

	def __init__(self, *, diagnostic_sink: DiagnosticSink | None = None) -> None:
		self._lock = threading.RLock()
		self._diagnostic_sink = diagnostic_sink
		self._active_game_ids: set[str] = set()
		# A fresh never-connected installation remains usable for offline analysis.
		self._account_relevant = False
		self._account_authoritative = True
		self._revision = 0
		self._publish_lock = threading.RLock()
		self._last_published_revision = 0
		self._listeners: list[Callable[[int], None]] = []

	@property
	def revision(self) -> int:
		with self._lock:
			return self._revision

	@property
	def active_competitive_game_ids(self) -> frozenset[str]:
		with self._lock:
			return frozenset(self._active_game_ids)

	@property
	def account_activity(self) -> AccountActivitySnapshot:
		with self._lock:
			return AccountActivitySnapshot(
				frozenset(self._active_game_ids),
				self._account_relevant,
				self._account_authoritative,
				self._revision,
			)

	def evaluate(self, request: PolicyRequest, *, record_denial: bool = True) -> PolicyDecision:
		"""Answer one policy question, recording a refusal unless it is only a query.

		``record_denial=False`` is for read-only capability *queries* — the UI asks
		"may I use this?" on every render to enable or disable a control, and
		recording each "no" filled the diagnostics with hundreds of identical
		``policy_denied`` lines that hid genuine refusals. Enforcement paths
		(:meth:`require`, and therefore every ``require_capability``) keep the
		default and are still recorded, now naming the capability that was refused.
		"""
		if not isinstance(request, PolicyRequest):
			raise TypeError("request must be a PolicyRequest")
		with self._lock:
			decision = self._evaluate_locked(request)
			decision = PolicyDecision(
				decision.allowed,
				decision.reason_code,
				decision.explanation,
				self._revision,
			)
		if not decision.allowed and record_denial:
			capability = request.capability
			record_diagnostic(
				self._diagnostic_sink,
				DiagnosticEvent(
					DiagnosticKind.POLICY_DENIED,
					# The capability is the useful identity: every one of these
					# requests shares the same action, so naming only the action made
					# a recorded refusal impossible to act on.
					operation=(
						capability.value if capability is not None else request.action.value
					),
					outcome="denied",
					reason_code=decision.reason_code.value if decision.reason_code is not None else None,
				),
			)
		return decision

	def require(self, request: PolicyRequest) -> PolicyDecision:
		decision = self.evaluate(request)
		if not decision.allowed:
			raise PolicyError(decision.explanation, decision.reason_code)
		return decision

	def is_current(self, decision: PolicyDecision) -> bool:
		if not isinstance(decision, PolicyDecision):
			return False
		with self._lock:
			return decision.policy_revision == self._revision

	def engine_authorization_revision(self, context: GameContext | str) -> int:
		"""Only an online-playing source follows account activity revisions."""
		return self.revision if self.engine_authorization_uses_account_activity(context) else 0

	@staticmethod
	def engine_authorization_uses_account_activity(context: GameContext | str) -> bool:
		return GameContext(context) in {GameContext.ACTIVE_COMPETITIVE_GAME, GameContext.CORRESPONDENCE_GAME}

	def is_engine_decision_current(
		self,
		decision: PolicyDecision,
		context: GameContext | str,
	) -> bool:
		if not isinstance(decision, PolicyDecision):
			return False
		return not self.engine_authorization_uses_account_activity(context) or self.is_current(decision)

	def subscribe_revision_changes(self, listener: Callable[[int], None]) -> Callable[[], None]:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def mark_account_activity_unknown(self) -> None:
		with self._lock:
			changed = not self._account_relevant or self._account_authoritative
			self._account_relevant = True
			self._account_authoritative = False
			change = self._bump_revision_locked() if changed else None
		self._notify(change)

	def restore_active_games(self, game_ids) -> None:
		"""Restore the protected marker as active but unconfirmed account state."""
		current = self._validated_ids(game_ids)
		with self._lock:
			changed = (
				current != self._active_game_ids
				or not self._account_relevant
				or self._account_authoritative
			)
			self._active_game_ids = current
			self._account_relevant = True
			self._account_authoritative = False
			change = self._bump_revision_locked() if changed else None
		self._notify(change)

	def restore_never_connected_if_unchanged(self, expected_revision: int) -> None:
		"""Clear startup placeholder unknown status when async marker check finds no marker."""
		with self._lock:
			if self._revision != expected_revision or self._active_game_ids:
				return
			self._account_relevant = False
			self._account_authoritative = True
			change = self._bump_revision_locked()
		self._notify(change)

	def register_active_competitive_game(self, game_id: str) -> None:
		current = self._validated_ids((game_id,))
		with self._lock:
			changed = bool(current - self._active_game_ids) or not self._account_relevant
			self._active_game_ids.update(current)
			self._account_relevant = True
			change = self._bump_revision_locked() if changed else None
		self._notify(change)

	def remove_active_competitive_game(self, game_id: str) -> bool:
		current = self._validated_ids((game_id,))
		with self._lock:
			if not current.issubset(self._active_game_ids):
				return False
			self._active_game_ids.difference_update(current)
			change = self._bump_revision_locked()
		self._notify(change)
		return True

	def reconcile_active_competitive_games(self, game_ids) -> tuple[str, ...]:
		"""Replace protected activity only from an authoritative account refresh."""
		current = self._validated_ids(game_ids)
		with self._lock:
			removed = tuple(sorted(self._active_game_ids - current))
			changed = (
				current != self._active_game_ids
				or not self._account_relevant
				or not self._account_authoritative
			)
			self._active_game_ids = current
			self._account_relevant = True
			self._account_authoritative = True
			change = self._bump_revision_locked() if changed else None
		self._notify(change)
		return removed

	def _bump_revision_locked(self) -> tuple[int, tuple[Callable[[int], None], ...]]:
		"""Commit one revision and capture the listeners current at that transition."""
		self._revision += 1
		return self._revision, tuple(self._listeners)

	def _notify(self, change: tuple[int, tuple[Callable[[int], None], ...]] | None) -> None:
		"""Publish a committed revision outside the state lock, once and in order.

		The revision belongs to the transition that produced it, and a revision no newer
		than one already published is dropped, so listeners never observe a stale number
		even if two threads commit concurrently.
		"""
		if change is None:
			return
		revision, listeners = change
		with self._publish_lock:
			if revision <= self._last_published_revision:
				return
			self._last_published_revision = revision
			for listener in listeners:
				try:
					listener(revision)
				except Exception:
					log.exception("Policy revision listener failed")

	def _evaluate_locked(self, request: PolicyRequest) -> PolicyDecision:
		action = request.action
		capability = request.capability
		if action in _ENGINE_ACTIONS:
			capability = Capability.ENGINE_RECOMMENDATIONS
		elif action is PolicyAction.HYPOTHETICAL_BRANCH_EDITING:
			capability = Capability.HYPOTHETICAL_BRANCH_EDITING
		elif action is PolicyAction.REAL_MOVE_SUBMISSION:
			capability = Capability.MOVE_SUBMISSION

		if capability is not None and capability not in request.source_capabilities:
			return self._deny(PolicyReasonCode.SOURCE_CAPABILITY_UNAVAILABLE)

		if action is PolicyAction.REAL_MOVE_SUBMISSION:
			if not request.position_writable:
				return self._deny(PolicyReasonCode.POSITION_NOT_WRITABLE)
			if not request.authorization_fresh:
				return self._deny(PolicyReasonCode.AUTHORIZATION_STALE)
			return self._allow()

		if capability is Capability.HYPOTHETICAL_BRANCH_EDITING:
			if request.context is GameContext.CORRESPONDENCE_GAME:
				return self._deny(PolicyReasonCode.CORRESPONDENCE_RESTRICTED)
			if request.context is GameContext.ACTIVE_COMPETITIVE_GAME:
				return self._deny(PolicyReasonCode.CONTEXT_RESTRICTED)

		if action in _ENGINE_ACTIONS or capability in _ASSISTANCE_CAPABILITIES:
			if not request.authorization_fresh:
				return self._deny(PolicyReasonCode.AUTHORIZATION_STALE)
			if request.context is GameContext.CORRESPONDENCE_GAME:
				return self._deny(PolicyReasonCode.CORRESPONDENCE_RESTRICTED)
			if self.engine_authorization_uses_account_activity(request.context):
				if self._active_game_ids:
					return self._deny(PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME)
				if self._account_relevant and not self._account_authoritative:
					return self._deny(PolicyReasonCode.ACCOUNT_ACTIVITY_UNKNOWN)

		if capability is not None and not capability_allowed(request.context, capability):
			return self._deny(PolicyReasonCode.CONTEXT_RESTRICTED)
		return self._allow()

	def _allow(self) -> PolicyDecision:
		return PolicyDecision(True, None, "Allowed.", self._revision)

	def _deny(self, reason_code: PolicyReasonCode) -> PolicyDecision:
		return PolicyDecision(False, reason_code, _EXPLANATIONS[reason_code], self._revision)

	@staticmethod
	def _validated_ids(game_ids) -> set[str]:
		ids = set(game_ids)
		if any(not isinstance(game_id, str) or not game_id for game_id in ids):
			raise ValueError("active game ids must be nonempty strings")
		return ids
