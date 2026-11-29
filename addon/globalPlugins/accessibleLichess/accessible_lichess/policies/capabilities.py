from enum import Enum


class GameContext(str, Enum):
	OFFLINE_ANALYSIS = "offlineAnalysis"
	COMPLETED_GAME_REVIEW = "completedGameReview"
	TRAINING = "training"
	LIVE_SPECTATOR = "liveSpectator"
	ACTIVE_COMPETITIVE_GAME = "activeCompetitiveGame"


class Capability(str, Enum):
	ENGINE_RECOMMENDATIONS = "engineRecommendations"
	AI_MOVE_SUGGESTIONS = "aiMoveSuggestions"
	EXTERNAL_EVALUATIONS = "externalEvaluations"


class PolicyError(PermissionError):
	"""Raised when a requested chess capability is disallowed by game context."""


def capability_allowed(context: GameContext, capability: Capability) -> bool:
	if context is GameContext.ACTIVE_COMPETITIVE_GAME:
		return capability not in {
			Capability.ENGINE_RECOMMENDATIONS,
			Capability.AI_MOVE_SUGGESTIONS,
			Capability.EXTERNAL_EVALUATIONS,
		}
	return True
