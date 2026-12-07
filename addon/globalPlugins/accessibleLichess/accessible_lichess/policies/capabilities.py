from enum import Enum


class GameContext(str, Enum):
	OFFLINE_ANALYSIS = "offlineAnalysis"
	ENGINE_ANALYSIS = "engineAnalysis"
	LOCAL_ENGINE_GAME = "localEngineGame"
	COMPLETED_GAME_REVIEW = "completedGameReview"
	TRAINING = "training"
	LIVE_SPECTATOR = "liveSpectator"
	ACTIVE_COMPETITIVE_GAME = "activeCompetitiveGame"
	CORRESPONDENCE_GAME = "correspondenceGame"


class Capability(str, Enum):
	BOARD_INSPECTION = "boardInspection"
	SOURCE_HISTORY_NAVIGATION = "sourceHistoryNavigation"
	HYPOTHETICAL_BRANCH_EDITING = "hypotheticalBranchEditing"
	ENGINE_RECOMMENDATIONS = "engineRecommendations"
	AI_MOVE_SUGGESTIONS = "aiMoveSuggestions"
	EXTERNAL_EVALUATIONS = "externalEvaluations"
	MOVE_SUBMISSION = "moveSubmission"


class PolicyAction(str, Enum):
	CAPABILITY_ACCESS = "capabilityAccess"
	HYPOTHETICAL_BRANCH_EDITING = "hypotheticalBranchEditing"
	ENGINE_ANALYSIS = "engineAnalysis"
	ANALYSIS_MUTATION = "analysisMutation"
	ENGINE_RESULT_PRESENTATION = "engineResultPresentation"
	REAL_MOVE_SUBMISSION = "realMoveSubmission"


class PolicyReasonCode(str, Enum):
	SOURCE_CAPABILITY_UNAVAILABLE = "sourceCapabilityUnavailable"
	CORRESPONDENCE_RESTRICTED = "correspondenceRestricted"
	CONTEXT_RESTRICTED = "contextRestricted"
	ACCOUNT_ACTIVE_COMPETITIVE_GAME = "accountActiveCompetitiveGame"
	ACCOUNT_ACTIVITY_UNKNOWN = "accountActivityUnknown"
	POSITION_NOT_WRITABLE = "positionNotWritable"
	AUTHORIZATION_STALE = "authorizationStale"
	INTERACTION_MODE_RESTRICTED = "interactionModeRestricted"


class PolicyError(PermissionError):
	"""Raised when a requested chess capability is disallowed by game context."""

	def __init__(self, message: str, reason_code: PolicyReasonCode | str | None = None):
		super().__init__(message)
		self.reason_code = PolicyReasonCode(reason_code) if reason_code is not None else None


_ALL_CONTEXTS = frozenset(GameContext)
_COMPETITIVE_CONTEXTS = frozenset({GameContext.ACTIVE_COMPETITIVE_GAME, GameContext.CORRESPONDENCE_GAME})
_ANALYSIS_CONTEXTS = frozenset(
	{
		GameContext.OFFLINE_ANALYSIS,
		GameContext.ENGINE_ANALYSIS,
		GameContext.LOCAL_ENGINE_GAME,
		GameContext.COMPLETED_GAME_REVIEW,
		GameContext.TRAINING,
		GameContext.LIVE_SPECTATOR,
	}
)

# One row per capability; a context missing from the row is denied. Listing a capability
# here is mandatory, so a new capability fails closed until its row is written.
_ALLOWED_CONTEXTS: dict[Capability, frozenset[GameContext]] = {
	Capability.BOARD_INSPECTION: _ALL_CONTEXTS,
	Capability.SOURCE_HISTORY_NAVIGATION: _ALL_CONTEXTS,
	Capability.MOVE_SUBMISSION: _ALL_CONTEXTS,
	Capability.HYPOTHETICAL_BRANCH_EDITING: _ALL_CONTEXTS - _COMPETITIVE_CONTEXTS,
	Capability.ENGINE_RECOMMENDATIONS: _ANALYSIS_CONTEXTS,
	Capability.AI_MOVE_SUGGESTIONS: _ALL_CONTEXTS - _COMPETITIVE_CONTEXTS,
	Capability.EXTERNAL_EVALUATIONS: _ALL_CONTEXTS - _COMPETITIVE_CONTEXTS,
}


def capability_allowed(context: GameContext, capability: Capability) -> bool:
	"""Return whether one source context permits a capability, per the explicit matrix."""
	return GameContext(context) in _ALLOWED_CONTEXTS[Capability(capability)]
