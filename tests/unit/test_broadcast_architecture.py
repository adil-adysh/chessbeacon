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
