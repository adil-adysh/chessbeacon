from pathlib import Path

import pytest

from globalPlugins.accessibleLichess.accessible_lichess.engine.configuration import (
	EngineConfigurationError,
	save_engine_options,
	serialize_engine_options,
	validate_engine_options,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineOptions


def test_default_options_use_three_variations_and_a_bounded_time_limit() -> None:
	options = EngineOptions()
	assert options.multipv == 3
	assert options.time_limit == 2.0
	assert options.depth_limit is None


def test_time_limit_preferences_match_the_integer_nvda_config_spec() -> None:
	preferences = serialize_engine_options(EngineOptions(time_limit=2.0))
	assert preferences["timeLimit"] == 2
	assert isinstance(preferences["timeLimit"], int)


def test_saving_options_uses_only_nvda_config_item_assignment() -> None:
	class ItemAssignmentSection:
		def __init__(self):
			self.values = {}

		def __setitem__(self, key, value):
			self.values[key] = value

	section = ItemAssignmentSection()
	save_engine_options(section, EngineOptions())
	assert section.values["timeLimit"] == 2
	assert section.values["multipv"] == 3


def test_valid_options_normalize_an_existing_executable_path() -> None:
	options = validate_engine_options(EngineOptions(path=str(Path(__file__).resolve())))
	assert options.path == str(Path(__file__).resolve())


@pytest.mark.parametrize(
	"updates",
	[
		{"threads": 0},
		{"hash_mb": 0},
		{"multipv": 0},
		{"multipv": 129},
		{"time_limit": 0},
		{"depth_limit": 0},
		{"pv_length": 0},
		{"verbosity": "verbose"},
	],
)
def test_invalid_engine_options_are_rejected(updates: dict[str, object]) -> None:
	with pytest.raises(EngineConfigurationError):
		validate_engine_options(EngineOptions(**updates))


def test_missing_engine_executable_is_reported() -> None:
	with pytest.raises(EngineConfigurationError, match="does not exist"):
		validate_engine_options(EngineOptions(path="missing-stockfish.exe"))


def test_directory_is_not_accepted_as_engine_executable() -> None:
	with pytest.raises(EngineConfigurationError, match="file"):
		validate_engine_options(EngineOptions(path=str(Path(__file__).resolve().parent)))
