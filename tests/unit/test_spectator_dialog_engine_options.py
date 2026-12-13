from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

_PKG_ROOT = Path(__file__).resolve().parents[2] / "addon" / "globalPlugins" / "accessibleLichess"
for _path in (str(_PKG_ROOT / "vendor"), str(_PKG_ROOT)):
	if _path not in sys.path:
		sys.path.insert(0, _path)

from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

_ensure_fake_wx_and_nvda()

from accessible_lichess.engine.models import EngineOptions, EngineRole
from accessible_lichess.ui import spectator_dialogs

from tests.support.analysis_intent import AnalysisIntentStub


def _dialog_with_engines(dialog_type, *, selection=None):
	dialog = dialog_type.__new__(dialog_type)
	dialog._engine_settings = SimpleNamespace(
		current=lambda: SimpleNamespace(options=EngineOptions()),
	)
	dialog._engine_selection = selection
	return dialog


class _Selection:
	def __init__(self, options: EngineOptions) -> None:
		self.options = options
		self.roles: list[EngineRole] = []

	def resolve_options(self, role: EngineRole) -> EngineOptions:
		self.roles.append(role)
		return self.options


def test_the_watch_game_dialog_resolves_analysis_engine_options() -> None:
	"""Pressing analyse in a watched game must not fail on a missing helper.

	``_start_analysis`` asks the dialog for engine options; only
	``WatchLiveDialog`` defined the lookup, so analysis in the game window raised
	``AttributeError: 'WatchGameDialog' object has no attribute
	'_current_engine_options'`` and never started.
	"""
	fallback = _dialog_with_engines(spectator_dialogs.WatchGameDialog)
	assert isinstance(fallback._current_engine_options(), EngineOptions)

	options = EngineOptions(multipv=3)
	selection = _Selection(options)
	chosen = _dialog_with_engines(spectator_dialogs.WatchGameDialog, selection=selection)
	assert chosen._current_engine_options() is options
	assert selection.roles == [EngineRole.ANALYSIS]


def test_both_spectator_dialogs_share_the_engine_option_lookup() -> None:
	assert spectator_dialogs.WatchGameDialog._current_engine_options is (
		spectator_dialogs.WatchLiveDialog._current_engine_options
	)


def test_start_analysis_passes_a_lazy_options_provider_to_the_controller() -> None:
	dialog = _dialog_with_engines(spectator_dialogs.WatchGameDialog)
	options = EngineOptions(path="C:/engines/stockfish.exe", multipv=2)
	dialog._engine_selection = _Selection(options)
	dialog._analysis_result = None
	dialog.analysis_orchestrator = AnalysisIntentStub()
	dialog.engine_results = SimpleNamespace(Clear=lambda: None)
	dialog._leave_variation = lambda: None
	dialog.analysis_source = SimpleNamespace(fen="8/8/8/8/8/8/8/K6k w - - 0 1")
	recorded: dict[str, object] = {}

	def enable_auto_analysis(provider, *, callback=None):
		recorded["provider"] = provider
		recorded["callback"] = callback
		return "auto-1"

	dialog.engine_controller = SimpleNamespace(enable_auto_analysis=enable_auto_analysis)
	dialog.analysis_status = SimpleNamespace(SetLabel=lambda text: recorded.__setitem__("status", text))
	dialog._update_engine_analysis_controls = lambda: recorded.__setitem__("controls", True)
	dialog._announce = lambda *args, **kwargs: recorded.__setitem__("announced", args)

	dialog._start_analysis()

	provider = recorded["provider"]
	assert callable(provider), "the controller is given the lazy provider, not a snapshot"
	assert provider() is options
	assert recorded["status"] == "Automatic analysis enabled"
	assert recorded["controls"] is True
	assert recorded["announced"], "starting analysis must be announced"


def test_starting_analysis_without_an_engine_says_what_to_do() -> None:
	dialog = _dialog_with_engines(spectator_dialogs.WatchGameDialog)
	assert dialog._current_engine_options().path is None
	announcements: list[str] = []
	dialog._announce = lambda message, *args, **kwargs: announcements.append(message)
	controls: list[bool] = []
	dialog._update_engine_analysis_controls = lambda: controls.append(True)

	def must_not_start(*args, **kwargs):
		raise AssertionError("analysis must not start without an engine")

	dialog.engine_controller = SimpleNamespace(enable_auto_analysis=must_not_start)

	dialog._start_analysis()

	assert announcements == ["Choose an installed UCI engine executable first."]
	assert controls == [True], "the analysis controls are refreshed after the refusal"
