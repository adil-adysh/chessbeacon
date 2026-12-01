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


@pytest.mark.parametrize(
	("mode_name", "is_historical", "blocked"),
	[
		("ANALYZE", True, False),
		("PLAY", True, True),
		("VIEW", True, True),
		("PLAY", False, False),
		("VIEW", False, False),
	],
)
def test_historical_source_blocks_real_moves_except_in_analyze_mode(
	mode_name: str,
	is_historical: bool,
	blocked: bool,
) -> None:
	module = importlib.import_module(
		"globalPlugins.accessibleLichess.accessible_lichess.controller.interaction_mode"
	)
	mode = getattr(module.InteractionMode, mode_name)
	assert module.historical_position_blocks_real_move(mode, is_historical) is blocked


def test_controller_interaction_mode_is_the_application_contract() -> None:
	application = importlib.import_module(
		"globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode"
	)
	compatibility = importlib.import_module(
		"globalPlugins.accessibleLichess.accessible_lichess.controller.interaction_mode"
	)
	assert compatibility.InteractionMode is application.InteractionMode
	assert compatibility.InteractionModeState is application.InteractionModeState
	assert compatibility.historical_position_blocks_real_move is application.historical_position_blocks_real_move


@pytest.mark.parametrize(
	("intent", "can_play", "can_analyze", "expected"),
	[
		("play", True, False, "play"),
		("play", False, False, "view"),
		("analyze", True, True, "analyze"),
		("analyze", True, False, "view"),
		("view", True, True, "view"),
	],
)
def test_activity_default_mode_resolves_from_intent_and_capabilities(intent, can_play, can_analyze, expected):
	module = importlib.import_module(
		"globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode"
	)
	assert module.resolve_default_mode(
		intent,
		can_play=can_play,
		can_analyze=can_analyze,
	).value == expected
