from dataclasses import replace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.engine.configuration import serialize_engine_options
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	EngineDifficulty,
	EngineOptions,
	ExplorationBudgets,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.settings import (
	EngineSettingsSnapshot,
	EngineSettingsStore,
	load_engine_settings,
	prefetch_block_reason,
	resolve_analysis_search,
	resolve_exploration_stage_options,
	resolve_opponent_search,
	validate_exploration_budgets,
)


def _section(options: EngineOptions | None = None, budgets: ExplorationBudgets | None = None) -> dict:
	options = options or EngineOptions()
	budgets = budgets or ExplorationBudgets()
	section = dict(serialize_engine_options(options))
	section["explorationStageSeconds"] = int(budgets.per_stage_seconds)
	section["explorationOverallSeconds"] = int(budgets.overall_seconds)
	return section


def test_analysis_uses_configured_time_when_no_depth_or_node_limit() -> None:
	limits = resolve_analysis_search(EngineOptions(time_limit=5, multipv=3, pv_length=8), max_seconds=600)

	assert limits.time == 5
	assert limits.depth is None and limits.nodes is None
	assert (limits.multipv, limits.pv_length) == (3, 8)
	assert limits.replaces_time_with is None


def test_analysis_time_is_clamped_to_the_service_safety_bound() -> None:
	limits = resolve_analysis_search(EngineOptions(time_limit=600), max_seconds=5)

	assert limits.time == 5


@pytest.mark.parametrize(
	("options", "reason"),
	[
		(EngineOptions(depth_limit=20), "depth limit"),
		(EngineOptions(node_limit=1_000_000), "node limit"),
		(EngineOptions(depth_limit=20, node_limit=1_000_000), "depth and node limits"),
	],
)
def test_depth_and_node_limits_replace_the_time_limit(options: EngineOptions, reason: str) -> None:
	limits = resolve_analysis_search(options, max_seconds=600)

	assert limits.time is None
	assert limits.replaces_time_with == reason
	assert limits.depth == options.depth_limit
	assert limits.nodes == options.node_limit


def test_exploration_stage_caps_analysis_time_and_keeps_requested_multipv() -> None:
	stage = resolve_exploration_stage_options(
		EngineOptions(time_limit=30, pv_length=12),
		ExplorationBudgets(per_stage_seconds=5, overall_seconds=60),
		multipv=2,
		pv_length=4,
	)

	assert stage.time_limit == 5
	assert stage.multipv == 2
	assert stage.pv_length == 4


def test_opponent_search_uses_difficulty_not_analysis_preferences() -> None:
	options = EngineOptions(time_limit=30, depth_limit=25, node_limit=10_000_000)

	assert resolve_opponent_search(options, EngineDifficulty.MAXIMUM, max_seconds=600) == 3.0
	assert resolve_opponent_search(options, EngineDifficulty.BEGINNER, max_seconds=600) == 0.25
	assert resolve_opponent_search(options, EngineDifficulty.MAXIMUM, max_seconds=1.0) == 1.0


@pytest.mark.parametrize(
	("options", "reason"),
	[
		(EngineOptions(), None),
		(EngineOptions(time_limit=2), None),
		(EngineOptions(time_limit=3), "time_limit"),
		(EngineOptions(depth_limit=10), "depth_limit"),
		(EngineOptions(node_limit=1000), "node_limit"),
	],
)
def test_prefetch_eligibility_reports_the_blocking_preference(options: EngineOptions, reason: str | None) -> None:
	assert prefetch_block_reason(options) == reason


def test_exploration_budgets_must_be_finite_positive_and_consistent() -> None:
	validate_exploration_budgets(ExplorationBudgets(per_stage_seconds=10, overall_seconds=60))

	for budgets in (
		ExplorationBudgets(per_stage_seconds=0, overall_seconds=60),
		ExplorationBudgets(per_stage_seconds=10, overall_seconds=5),
		ExplorationBudgets(per_stage_seconds=float("nan"), overall_seconds=60),
	):
		with pytest.raises(ValueError):
			validate_exploration_budgets(budgets)


def test_settings_store_round_trips_options_and_exploration_budgets() -> None:
	section = _section()
	store = EngineSettingsStore(section)
	updated = replace(EngineOptions(), threads=8, time_limit=9, prefetch=True)
	snapshot = EngineSettingsSnapshot(updated, ExplorationBudgets(per_stage_seconds=4, overall_seconds=20))

	store.save(snapshot)

	current = store.current()
	assert current.options == updated
	assert current.exploration_budgets == ExplorationBudgets(per_stage_seconds=4, overall_seconds=20)


def test_legacy_verbosity_values_map_to_new_shared_levels_and_stale_saves_preserve_them() -> None:
	section = _section()
	store = EngineSettingsStore(section)
	stale = store.current()
	section["verbosity"] = "minimal"
	assert store.current().options.verbosity == "advanced"
	store.save(replace(stale, options=replace(stale.options, threads=4)))
	assert section["verbosity"] == "advanced"
	store.set_verbosity("beginner")
	assert store.current().options.verbosity == "beginner"


def test_store_current_returns_a_fresh_snapshot_after_external_change() -> None:
	section = _section()
	store = EngineSettingsStore(section)
	first = store.current()

	section["threads"] = 3
	second = store.current()

	assert first.options.threads != second.options.threads
	assert second.options.threads == 3


def test_settings_store_notifies_other_stores_backed_by_the_same_section() -> None:
	section = _section()
	writer = EngineSettingsStore(section)
	observer = EngineSettingsStore(section)
	changes = []
	unsubscribe = observer.subscribe(lambda: changes.append(observer.current()))

	updated = replace(writer.current(), options=replace(writer.current().options, time_limit=7))
	writer.save(updated)
	assert len(changes) == 1
	assert changes[0].options.time_limit == 7

	writer.set_verbosity("advanced")
	assert len(changes) == 2
	assert changes[1].options.verbosity == "advanced"
	unsubscribe()


def test_load_settings_defaults_missing_exploration_keys_without_losing_options() -> None:
	section = serialize_engine_options(EngineOptions(threads=4))

	snapshot = load_engine_settings(section)

	assert snapshot.options.threads == 4
	assert snapshot.exploration_budgets == ExplorationBudgets()
