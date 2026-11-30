from collections.abc import Callable
from enum import Enum

from ..policies.capabilities import PolicyError


class InteractionMode(str, Enum):
	"""How the user may interact with the currently selected chess position."""

	VIEW = "view"
	ANALYZE = "analyze"
	PLAY = "play"


def historical_position_blocks_real_move(mode: InteractionMode | str, is_historical: bool) -> bool:
	"""Whether the current historical source forbids submitting a real game move."""
	return bool(is_historical) and InteractionMode(mode) is not InteractionMode.ANALYZE


class InteractionModeState:
	"""Tracks interaction mode separately from the source game and its capabilities."""

	def __init__(self, mode: InteractionMode | str = InteractionMode.VIEW):
		self._mode = InteractionMode(mode)

	@property
	def mode(self) -> InteractionMode:
		return self._mode

	def set_mode(
		self,
		mode: InteractionMode | str,
		*,
		can_analyze: Callable[[], bool],
		can_play: Callable[[], bool],
	) -> InteractionMode:
		mode = InteractionMode(mode)
		if mode is InteractionMode.ANALYZE and not can_analyze():
			raise PolicyError("Analyze mode is not available for this source")
		if mode is InteractionMode.PLAY and not can_play():
			raise PolicyError("Play mode requires a writable game session")
		self._mode = mode
		return mode
