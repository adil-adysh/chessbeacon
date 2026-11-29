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
	ENGINE_RECOMMENDATIONS = "engineRecommendations"
	AI_MOVE_SUGGESTIONS = "aiMoveSuggestions"
	EXTERNAL_EVALUATIONS = "externalEvaluations"


class PolicyError(PermissionError):
	"""Raised when a requested chess capability is disallowed by game context."""


def capability_allowed(context: GameContext, capability: Capability) -> bool:
	if context in {GameContext.ACTIVE_COMPETITIVE_GAME, GameContext.CORRESPONDENCE_GAME}:
		return capability not in {
			Capability.ENGINE_RECOMMENDATIONS,
			Capability.AI_MOVE_SUGGESTIONS,
			Capability.EXTERNAL_EVALUATIONS,
		}
	if capability is Capability.ENGINE_RECOMMENDATIONS:
		return context in {
			GameContext.OFFLINE_ANALYSIS,
			GameContext.ENGINE_ANALYSIS,
			GameContext.LOCAL_ENGINE_GAME,
			GameContext.COMPLETED_GAME_REVIEW,
			GameContext.TRAINING,
			GameContext.LIVE_SPECTATOR,
		}
	return True
