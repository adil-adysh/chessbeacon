from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path("addon/globalPlugins/accessibleLichess/accessible_lichess")


def _imports(path: Path) -> set[str]:
	tree = ast.parse(path.read_text(encoding="utf-8"))
	imports = set()
	for node in ast.walk(tree):
		if isinstance(node, ast.Import):
			imports.update(alias.name for alias in node.names)
		elif isinstance(node, ast.ImportFrom):
			imports.add(node.module or "")
	return imports


def test_broadcast_models_do_not_depend_on_presentation() -> None:
	imports = _imports(ROOT / "application" / "broadcast_models.py")
	assert not any("presentation" in module for module in imports)


def test_broadcast_ui_projects_session_events_in_its_timer() -> None:
	source = (ROOT / "ui" / "broadcast_dialog.py").read_text(encoding="utf-8")
	imports = _imports(ROOT / "ui" / "broadcast_dialog.py")
	assert not any(module.endswith(("lichess.broadcasts", "lichess.broadcast_stream", "lichess.client")) for module in imports)
	assert "BroadcastRoundSession(" not in source
	assert "BroadcastRoundStreamService(" not in source
	assert "self._round_session.drain_events()" in source
	assert "self._round_session.snapshot()" in source
	assert "classify_broadcast_update" not in imports


def test_broadcast_ui_routes_discovery_through_the_controller() -> None:
	"""The dialog must not build a coroutine or a request of its own.

	Behaviour is covered in ``test_broadcast_browser_async.py``: the controller
	submits the read as a runtime task and the dialog only decides what to do with
	the completion. This guards the wiring, because a UI module that called the
	coroutine client directly would bypass the one-in-flight-per-kind rule and the
	shutdown cancellation.
	"""
	ui_source = (ROOT / "ui" / "broadcast_dialog.py").read_text(encoding="utf-8")
	for submit in ("submit_round_load", "submit_tournament_load", "submit_round_pgn",
			"submit_round_export"):
		assert f"self._controller.{submit}(" in ui_source, submit
	assert "async def " not in ui_source
	assert "await " not in ui_source

	integration = (
		ROOT.parent / "nvda_integration.py"
	).read_text(encoding="utf-8")
	assert "platform.async_broadcast_discovery(" in integration
	assert "async_discovery_factory=async_discovery_factory" in integration
	assert "dispatch=lambda callback: wx.CallAfter(callback)" in integration
