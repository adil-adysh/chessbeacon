"""Compatibility exports for the application-owned interaction mode contract."""

from ..application.interaction_mode import (
	InteractionMode,
	InteractionModeState,
	historical_position_blocks_real_move,
)

__all__ = ["InteractionMode", "InteractionModeState", "historical_position_blocks_real_move"]
