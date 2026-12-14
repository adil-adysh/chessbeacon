"""Cached-workspace recovery after a failed activation."""

from __future__ import annotations

import sys
import types
from types import SimpleNamespace
from typing import ClassVar

from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda


def _import_plugin(monkeypatch):
	_ensure_fake_wx_and_nvda()
	for name, factory in {
		"globalPluginHandler": lambda: _module("globalPluginHandler", GlobalPlugin=object),
		"gui": lambda: _module("gui", mainFrame=None),
		"scriptHandler": lambda: _module("scriptHandler", script=lambda **_k: (lambda fn: fn)),
		"addonHandler": lambda: _module("addonHandler", initTranslation=lambda: None),
		"nvwave": lambda: _module("nvwave", playWaveFile=lambda *_a, **_k: None),
		"config": lambda: _module("config", conf={"spec": {}}),
		"api": lambda: _module("api", getFocusObject=lambda: None),
		"tones": lambda: _module("tones", beep=lambda *_a, **_k: None),
	}.items():
		if name not in sys.modules:
			monkeypatch.setitem(sys.modules, name, factory())
	import logging

	from globalPlugins.accessibleLichess import nvda_integration

	# The NVDA log shim only implements warning/error; this module logs lifecycle failures.
	monkeypatch.setattr(nvda_integration, "log", logging.getLogger("test.nvda_integration"))
	return nvda_integration


def _module(name: str, **attributes):
	module = types.ModuleType(name)
	for key, value in attributes.items():
		setattr(module, key, value)
	return module


class _FakeWorkspace:
	created: ClassVar[list] = []

	def __init__(self, _parent, on_destroy, *_args, **_kwargs):
		self.on_destroy = on_destroy
		self.phase = "created"
		self.destroyed = False
		_FakeWorkspace.created.append(self)

	@property
	def workspace_is_reusable(self) -> bool:
		return self.phase not in {"closing", "closed"}

	@property
	def workspace_phase(self):
		return self.phase

	def Destroy(self) -> None:
		self.destroyed = True
		self.on_destroy(self)


class _Coordinator:
	def __init__(self, *, fail: bool) -> None:
		self.workspace = None
		self.fail = fail

	def set_workspace(self, workspace) -> None:
		self.workspace = workspace

	def open_activity(self, _activity, *, setup_new_game: bool = True) -> None:
		if self.fail:
			raise RuntimeError("activation failed")


def _plugin(nvda_integration, *, coordinator, workspace=None, review_workspace=None):
	from globalPlugins.accessibleLichess.accessible_lichess.application.activity_registry import (
		ActivityRegistry,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import NavigationModel

	plugin = nvda_integration.GlobalPlugin.__new__(nvda_integration.GlobalPlugin)
	plugin._terminated = False
	plugin._navigation = NavigationModel()
	plugin._menu = SimpleNamespace(
		hide=lambda: None,
		show=lambda: None,
		focus=lambda: None,
	)
	plugin._coordinator = coordinator
	plugin._speech = SimpleNamespace()
	plugin._diagnostics = SimpleNamespace()
	plugin._sound_feedback = None
	plugin._sound_preferences = None
	plugin._ensure_platform = lambda: SimpleNamespace()
	plugin._shared_engine_settings = lambda: object()
	plugin._shared_analysis_job_manager = lambda: object()
	plugin._shared_engine_selection = lambda: object()
	plugin._open_chess_engines_modal = lambda *_a, **_k: None
	plugin._show_main_menu = lambda: plugin.menu_shown.append(True)
	plugin._announce_application = lambda _message: plugin.announcements.append(_message)
	plugin.menu_shown = []
	plugin.announcements = []
	registry = ActivityRegistry(
		{
			plugin._WORKSPACE_MAIN: lambda: _FakeWorkspace(None, plugin._on_dialog_destroy),
			plugin._WORKSPACE_REVIEW: lambda: _FakeWorkspace(None, plugin._on_dialog_destroy),
			plugin._WORKSPACE_PUZZLE_REVIEW: lambda: _FakeWorkspace(None, plugin._on_dialog_destroy),
			plugin._WORKSPACE_OFFLINE: lambda: _FakeWorkspace(None, plugin._on_dialog_destroy),
		},
		dispose=lambda workspace: workspace.Destroy(),
	)
	for activity, slot in plugin._WORKSPACE_ACTIVITIES.items():
		registry.register(activity, slot)
	if workspace is not None:
		registry.install(plugin._WORKSPACE_MAIN, workspace)
	if review_workspace is not None:
		registry.install(plugin._WORKSPACE_REVIEW, review_workspace)
	plugin._workspace_registry = registry
	return plugin


def test_a_new_workspace_that_fails_to_open_is_destroyed(monkeypatch) -> None:
	nvda_integration = _import_plugin(monkeypatch)
	_FakeWorkspace.created = []
	from globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import Activity

	coordinator = _Coordinator(fail=True)
	plugin = _plugin(nvda_integration, coordinator=coordinator)

	opened = plugin._show_workspace(Activity.REVIEW_ANALYZE)

	assert opened is False
	assert len(_FakeWorkspace.created) == 1
	assert _FakeWorkspace.created[0].destroyed is True
	assert plugin._workspace(plugin._WORKSPACE_REVIEW) is None
	assert plugin.menu_shown == [True]


def test_a_failed_cached_workspace_is_replaced_instead_of_reused(monkeypatch) -> None:
	nvda_integration = _import_plugin(monkeypatch)
	_FakeWorkspace.created = []
	from globalPlugins.accessibleLichess.accessible_lichess.application.workspace_lifecycle import (
		WorkspacePhase,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import Activity

	failed = _FakeWorkspace(None, lambda _workspace: None)
	failed.phase = WorkspacePhase.FAILED
	coordinator = _Coordinator(fail=True)
	plugin = _plugin(nvda_integration, coordinator=coordinator, review_workspace=failed)

	opened = plugin._show_workspace(Activity.REVIEW_ANALYZE)

	assert opened is False
	assert failed.destroyed is True
	# The failed instance was retried (FAILED is restartable), then discarded
	# because the retry also failed; no stale instance remains cached.
	assert _FakeWorkspace.created == [failed]
	assert plugin._workspace(plugin._WORKSPACE_REVIEW) is None


def test_a_cached_workspace_with_an_unrelated_refresh_failure_keeps_its_state(monkeypatch) -> None:
	nvda_integration = _import_plugin(monkeypatch)
	_FakeWorkspace.created = []
	from globalPlugins.accessibleLichess.accessible_lichess.application.workspace_lifecycle import (
		WorkspacePhase,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import Activity

	cached = _FakeWorkspace(None, lambda _workspace: None)
	cached.phase = WorkspacePhase.ACTIVE
	_FakeWorkspace.created = []
	coordinator = _Coordinator(fail=True)
	plugin = _plugin(nvda_integration, coordinator=coordinator, review_workspace=cached)

	opened = plugin._show_workspace(Activity.REVIEW_ANALYZE)

	assert opened is False
	assert cached.destroyed is False
	assert plugin._workspace(plugin._WORKSPACE_REVIEW) is cached
	assert _FakeWorkspace.created == []


def test_a_closed_cached_workspace_is_replaced_before_opening(monkeypatch) -> None:
	nvda_integration = _import_plugin(monkeypatch)
	_FakeWorkspace.created = []
	from globalPlugins.accessibleLichess.accessible_lichess.application.workspace_lifecycle import (
		WorkspacePhase,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import Activity

	retired = _FakeWorkspace(None, lambda _workspace: None)
	retired.phase = WorkspacePhase.CLOSED
	_FakeWorkspace.created = []
	coordinator = _Coordinator(fail=False)
	plugin = _plugin(nvda_integration, coordinator=coordinator, review_workspace=retired)

	opened = plugin._show_workspace(Activity.REVIEW_ANALYZE)

	assert opened is True
	assert retired.destroyed is True
	assert plugin._workspace(plugin._WORKSPACE_REVIEW) is not retired
	assert plugin._workspace(plugin._WORKSPACE_REVIEW) is _FakeWorkspace.created[0]


def test_activities_share_or_separate_workspaces_by_slot(monkeypatch) -> None:
	nvda_integration = _import_plugin(monkeypatch)
	_FakeWorkspace.created = []
	from globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import Activity

	coordinator = _Coordinator(fail=False)
	plugin = _plugin(nvda_integration, coordinator=coordinator)

	assert plugin._show_workspace(Activity.OFFLINE) is True
	offline = plugin._workspace(plugin._WORKSPACE_OFFLINE)
	assert offline is not None

	assert plugin._show_workspace(Activity.SETTINGS) is True
	assert plugin._workspace(plugin._WORKSPACE_OFFLINE) is offline

	assert plugin._show_workspace(Activity.ONLINE) is True
	main = plugin._workspace(plugin._WORKSPACE_MAIN)
	assert main is not None and main is not offline

	assert plugin._show_workspace(Activity.REVIEW_ANALYZE) is True
	review = plugin._workspace(plugin._WORKSPACE_REVIEW)
	assert review is not None and review not in (offline, main)

	assert len(set(plugin._workspaces())) == 3
	assert coordinator.workspace is review


def test_puzzle_analysis_uses_its_own_cached_review_workspace(monkeypatch) -> None:
	nvda_integration = _import_plugin(monkeypatch)
	_FakeWorkspace.created = []
	from globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import Activity

	plugin = _plugin(nvda_integration, coordinator=_Coordinator(fail=False))

	assert plugin._show_workspace(Activity.PUZZLE_ANALYSIS, setup_new_game=False) is True
	puzzle_review = plugin._workspace(plugin._WORKSPACE_PUZZLE_REVIEW)
	assert puzzle_review is not None
	assert plugin._workspace(plugin._WORKSPACE_REVIEW) is None
	assert plugin._workspace_registry.slot_of(puzzle_review) == plugin._WORKSPACE_PUZZLE_REVIEW
