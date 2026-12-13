"""Activity-to-workspace caching and retirement have one owner."""

from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.activity_registry import (
	ActivityRegistry,
)


class _Workspace:
	def __init__(self, name: str) -> None:
		self.name = name
		self.destroyed = False


def _registry(*, dispose=None) -> tuple[ActivityRegistry, list[str]]:
	created: list[str] = []

	def factory(slot: str):
		def create() -> _Workspace:
			created.append(slot)
			return _Workspace(slot)

		return create

	registry = ActivityRegistry(
		{"main": factory("main"), "review": factory("review"), "offline": factory("offline")},
		dispose=dispose,
	)
	return registry, created


def test_activities_can_share_a_slot_and_creation_is_lazy() -> None:
	registry, created = _registry()
	registry.register("offline", "offline")
	registry.register("settings", "offline")
	registry.register("review", "review")

	assert created == []
	assert registry.resolve("offline") is None
	assert registry.resolve("settings") is None

	offline = registry.get_or_create("offline")
	assert registry.get_or_create("settings") is offline
	assert registry.get_or_create("offline") is offline
	assert created == ["offline"]


def test_an_unmapped_activity_has_no_workspace() -> None:
	registry, _created = _registry()

	with pytest.raises(LookupError, match="no workspace slot"):
		registry.get_or_create("help")
	assert registry.slot_for("help") is None
	assert registry.resolve("help") is None


def test_install_adopts_an_empty_slot_and_rejects_a_different_occupant() -> None:
	registry, _created = _registry()
	first = _Workspace("first")
	second = _Workspace("second")

	registry.install("review", first)
	assert registry.instance("review") is first
	registry.install("review", first)
	with pytest.raises(ValueError, match="already occupied"):
		registry.install("review", second)


def test_slot_lookup_distinguishes_instances() -> None:
	registry, _created = _registry()
	registry.register("review", "review")
	workspace = registry.get_or_create("review")

	assert registry.slot_of(workspace) == "review"
	assert registry.slot_of(_Workspace("other")) is None


def test_retirement_disposes_once_and_tolerates_missing_workspaces() -> None:
	disposed: list[str] = []
	registry, _created = _registry(dispose=lambda workspace: disposed.append(workspace.name))
	registry.register("review", "review")
	workspace = registry.get_or_create("review")

	assert registry.retire("review") is True
	assert workspace not in registry.instances()
	assert registry.retire("review") is False
	assert disposed == ["review"]


def test_a_failing_disposer_still_drops_the_workspace() -> None:
	def explode(_workspace) -> None:
		raise RuntimeError("destroy failed")

	registry, _created = _registry(dispose=explode)
	registry.register("review", "review")
	registry.get_or_create("review")

	assert registry.retire("review") is True
	assert registry.instance("review") is None


def test_drop_forgets_a_workspace_without_disposing_it() -> None:
	disposed: list[str] = []
	registry, _created = _registry(dispose=lambda workspace: disposed.append(workspace.name))
	registry.register("review", "review")
	workspace = registry.get_or_create("review")

	assert registry.drop("review") is workspace
	assert registry.drop("review") is None
	assert disposed == []


def test_close_all_retires_every_cached_workspace() -> None:
	disposed: list[str] = []
	registry, _created = _registry(dispose=lambda workspace: disposed.append(workspace.name))
	for activity, slot in (("offline", "offline"), ("review", "review"), ("online", "main")):
		registry.register(activity, slot)
	registry.get_or_create("offline")
	registry.get_or_create("review")

	registry.close_all()
	registry.close_all()

	assert sorted(disposed) == ["offline", "review"]
	assert registry.instances() == ()


def test_unknown_slots_and_empty_factories_are_rejected() -> None:
	with pytest.raises(ValueError, match="factory"):
		ActivityRegistry({})

	registry, _created = _registry()
	with pytest.raises(ValueError, match="Unknown workspace slot"):
		registry.register("review", "missing")
	with pytest.raises(ValueError, match="Unknown workspace slot"):
		registry.install("missing", _Workspace("x"))
