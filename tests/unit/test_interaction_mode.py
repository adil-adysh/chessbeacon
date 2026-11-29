import importlib

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import PolicyError


def _mode_types():
	try:
		module = importlib.import_module(
			"globalPlugins.accessibleLichess.accessible_lichess.controller.interaction_mode"
		)
		return module.InteractionMode, module.InteractionModeState
	except (ImportError, AttributeError):
		pytest.fail("InteractionModeState must enforce explicit, authorized transitions", pytrace=False)


def test_read_only_view_is_always_available() -> None:
	InteractionMode, InteractionModeState = _mode_types()
	state = InteractionModeState(InteractionMode.PLAY)
	assert state.set_mode(
		InteractionMode.VIEW,
		can_analyze=lambda: False,
		can_play=lambda: False,
	) is InteractionMode.VIEW


def test_analyze_and_play_modes_require_their_own_source_authorization() -> None:
	InteractionMode, InteractionModeState = _mode_types()
	state = InteractionModeState()
	with pytest.raises(PolicyError, match="Analyze"):
		state.set_mode(InteractionMode.ANALYZE, can_analyze=lambda: False, can_play=lambda: True)
	assert state.mode is InteractionMode.VIEW

	with pytest.raises(PolicyError, match="Play"):
		state.set_mode(InteractionMode.PLAY, can_analyze=lambda: True, can_play=lambda: False)
	assert state.mode is InteractionMode.VIEW
	assert state.set_mode(InteractionMode.PLAY, can_analyze=lambda: False, can_play=lambda: True) is InteractionMode.PLAY
