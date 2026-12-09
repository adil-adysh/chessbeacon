import ast
from pathlib import Path

UI = Path("addon/globalPlugins/accessibleLichess/accessible_lichess/ui")


def test_workspace_initializes_before_refreshing_controls_and_subscribing() -> None:
	tree = ast.parse((UI / "workspace_dialog.py").read_text(encoding="utf-8"))
	dialog = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ChessDialog")
	methods = {node.name: node for node in dialog.body if isinstance(node, ast.FunctionDef)}

	def call_line(method: str, name: str) -> int:
		return next(
			node.lineno
			for node in ast.walk(methods[method])
			if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == name
		)

	assert call_line("__init__", "_build_online_controls") < call_line("__init__", "_update_account_controls")
	assert call_line("__init__", "_render_all") < call_line("__init__", "subscribe_revision_changes")


def _imports(path: Path) -> set[str]:
	tree = ast.parse(path.read_text(encoding="utf-8"))
	modules = set()
	for node in ast.walk(tree):
		if isinstance(node, ast.Import):
			modules.update(alias.name for alias in node.names)
		elif isinstance(node, ast.ImportFrom):
			modules.add(node.module or "")
	return modules


def test_workspace_dialog_does_not_import_plugin_or_spectator_dialogs() -> None:
	path = UI / "workspace_dialog.py"
	assert path.is_file()
	imports = _imports(path)
	assert not any("nvda_integration" in module or "spectator_dialogs" in module for module in imports)


def test_spectator_dialogs_do_not_import_global_plugin() -> None:
	path = UI / "spectator_dialogs.py"
	assert path.is_file()
	imports = _imports(path)
	assert not any("nvda_integration" in module for module in imports)


def test_broadcast_viewer_consumes_round_session_snapshots() -> None:
	source = (UI / "spectator_dialogs.py").read_text(encoding="utf-8")

	assert "broadcast_session.subscribe(" in source
	assert "def _on_broadcast_round_snapshot(" in source
	assert "wx.CallAfter(" in source
	assert "self._apply_broadcast_round_snapshot," in source
	assert "snapshot.correction_games.get(game.game_id)" in source
	assert "snapshot.correction_revisions.get(game.game_id)" in source
	assert "self._watcher.apply_broadcast_game(" not in source


def test_online_workspace_uses_the_semantic_game_update_classifier() -> None:
	source = (UI / "workspace_dialog.py").read_text(encoding="utf-8")

	assert "from ..application.game_updates import" in source
	assert "classify_game_update(self._last_online_update_state, update_state)" in source
	assert "if previous is not None and update.confirmed_moves:" in source


def test_accessible_list_adapter_remains_testable_without_wx_or_nvda() -> None:
	imports = _imports(UI / "accessible_list.py")
	assert not any(module == "wx" or module.startswith(("NVDAObjects", "api", "speech")) for module in imports)


def test_broadcast_account_actions_use_the_public_workspace_contract() -> None:
	source = (UI / "broadcast_dialog.py").read_text(encoding="utf-8")
	assert "_online_account" not in source
	assert "_online_oauth" not in source
	assert "_connect_lichess" not in source
	assert "_disconnect_lichess" not in source
	assert "connect_account()" in source
	assert "controller.disconnect_account" in source
	assert "authenticated_client()" not in source


def test_official_broadcast_dialog_injects_the_spectator_viewer() -> None:
	tree = ast.parse((UI / "broadcast_dialog.py").read_text(encoding="utf-8"))
	dialog = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "OfficialBroadcastsDialog")
	methods = {node.name: node for node in dialog.body if isinstance(node, ast.FunctionDef)}
	constructor = methods["__init__"]
	assert any(arg.arg == "viewer_factory" for arg in constructor.args.args)
	assert "WatchGameDialog(" not in ast.get_source_segment(
		(UI / "broadcast_dialog.py").read_text(encoding="utf-8"), methods["_watch_selected_game"]
	)
	assert "self._viewer_factory(" in ast.get_source_segment(
		(UI / "broadcast_dialog.py").read_text(encoding="utf-8"), methods["_watch_selected_game"]
	)


def test_official_broadcast_dialog_does_not_construct_network_services() -> None:
	source = (UI / "broadcast_dialog.py").read_text(encoding="utf-8")
	imports = _imports(UI / "broadcast_dialog.py")

	assert not any(module.endswith(("lichess.broadcasts", "lichess.broadcast_stream", "lichess.client")) for module in imports)
	assert "LichessBroadcastClient(" not in source
	assert "LichessClient(" not in source
	assert "BroadcastRoundStreamService(" not in source
	assert "BroadcastRoundSession(" not in source
	assert "threading.Thread(" not in source
	assert "controller.executor" in source
	assert "self._executor.submit(" in source


def test_global_plugin_reexports_the_dialog_compatibility_names() -> None:
	path = Path("addon/globalPlugins/accessibleLichess/nvda_integration.py")
	tree = ast.parse(path.read_text(encoding="utf-8"))

	all_names = next(
		node.value
		for node in tree.body
		if isinstance(node, ast.Assign)
		and any(isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets)
	)

	assert isinstance(all_names, ast.List)
	assert {value.value for value in all_names.elts if isinstance(value, ast.Constant)} >= {
		"ChessDialog",
		"WatchLiveDialog",
		"OfficialBroadcastsDialog",
		"WatchGameDialog",
	}


def test_review_only_dialog_skips_account_initialization_and_online_controls() -> None:
	tree = ast.parse((UI / "workspace_dialog.py").read_text(encoding="utf-8"))
	dialog = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ChessDialog")
	constructor = next(node for node in dialog.body if isinstance(node, ast.FunctionDef) and node.name == "__init__")
	review_switch = ast.parse("account_enabled", mode="eval").body
	online_branches = [
		node
		for node in ast.walk(constructor)
		if isinstance(node, (ast.If, ast.IfExp)) and ast.dump(node.test) == ast.dump(review_switch)
	]

	for name in ("_restore_active_game_guard", "_build_online_controls", "_update_account_controls"):
		calls = {
			node for node in ast.walk(constructor)
			if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == name
		}
		assert len(calls) == 1
		assert any(calls <= set(ast.walk(branch)) for branch in online_branches)


def test_local_workspaces_do_not_initialize_the_shared_online_account_policy():
	path = UI.parents[1] / "nvda_integration.py"
	tree = ast.parse(path.read_text(encoding="utf-8"))
	constructors = [
		node for node in ast.walk(tree)
		if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "ChessDialog"
	]
	assert len(constructors) == 3
	for call in constructors:
		policy = next(keyword.value for keyword in call.keywords if keyword.arg == "policy_service")
		if any(keyword.arg == "offline_only" for keyword in call.keywords):
			assert ast.unparse(policy) == "None if review_only or offline_only else self._account_policy()"
		else:
			assert ast.unparse(policy) == "self._account_policy()"


def test_workspace_stop_uses_the_existing_engine_stop_handler():
	tree = ast.parse((UI / "workspace_dialog.py").read_text(encoding="utf-8"))
	stop = next(
		node for node in ast.walk(tree)
		if isinstance(node, ast.FunctionDef) and node.name == "_stop_workspace_analysis"
	)
	assert any(
		isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
		and node.func.attr == "_stop_engine_analysis"
		and any(keyword.arg == "exploration_stopped" for keyword in node.keywords)
		for node in ast.walk(stop)
	)


def test_shared_command_field_preserves_rejected_input_and_restores_focus(monkeypatch):
	from importlib import import_module
	from sys import modules
	from types import SimpleNamespace

	fake_wx = SimpleNamespace(TextCtrl=object, KeyEvent=object, CommandEvent=object, EVT_TEXT_ENTER=object())
	monkeypatch.setitem(modules, "wx", fake_wx)
	module_name = "globalPlugins.accessibleLichess.accessible_lichess.ui.command_field"
	module = import_module(module_name)
	try:
		class Field:
			focused = False

			def SetName(self, name):
				self.name = name

			def SetHint(self, hint):
				self.hint = hint

			def Bind(self, event_type, handler):
				assert event_type is fake_wx.EVT_TEXT_ENTER
				self.enter = handler

			def GetValue(self):
				return self.value

			def ChangeValue(self, value):
				self.value = value

			def SetInsertionPointEnd(self):
				self.at_end = True

			def SetFocus(self):
				self.focused = True

		field = Field()
		commands = []
		messages = []

		def dispatch(command):
			commands.append(command.name)
			return module.CommandResult(command.name == "move", False, "Command result")

		adapter = module.CommandField(field, dispatch, lambda: None, messages.append)
		event = SimpleNamespace(StopPropagation=lambda: None)
		for value in ("e4", "eval", "definitely unknown"):
			field.value = value
			field.focused = False
			field.enter(event)
			assert field.value == value and field.focused

		assert commands == ["move", "analysis_eval"]
		assert len(messages) == 3
		assert adapter._history.recall("", previous=True) == "e4"
		assert field.name == "Command input"
	finally:
		modules.pop(module_name, None)


def test_command_field_transfers_focus_only_for_board_target(monkeypatch):
	from importlib import import_module
	from sys import modules
	from types import SimpleNamespace

	fake_wx = SimpleNamespace(TextCtrl=object, KeyEvent=object, CommandEvent=object, EVT_TEXT_ENTER=object())
	monkeypatch.setitem(modules, "wx", fake_wx)
	module_name = "globalPlugins.accessibleLichess.accessible_lichess.ui.command_field"
	module = import_module(module_name)
	try:
		class Field:
			def __init__(self):
				self.value = ""
				self.focus_count = 0

			def Bind(self, _event, handler):
				self.enter = handler

			def SetName(self, _name):
				pass

			def SetHint(self, _hint):
				pass

			def GetValue(self):
				return self.value

			def ChangeValue(self, value):
				self.value = value

			def SetInsertionPointEnd(self):
				self.at_end = True

			def SetFocus(self):
				self.focus_count += 1

		field = Field()
		dispatched = []
		board_focus_calls = 0

		def focus_board():
			nonlocal board_focus_calls
			board_focus_calls += 1

		def dispatch(command):
			dispatched.append((command.name, command.argument))
			if command.name == "board":
				return module.CommandResult(True, True, focus_target="board")
			return module.CommandResult(True, True)

		adapter = module.CommandField(field, dispatch, focus_board, lambda _msg: None)
		event = SimpleNamespace(StopPropagation=lambda: None)

		for text in ("b", "board", "b e4", "board e4"):
			dispatched.clear()
			field.focus_count = 0
			board_focus_calls = 0
			field.value = text
			field.enter(event)
			assert field.value == ""
			assert len(dispatched) == 1
			assert board_focus_calls == 1
			assert field.focus_count == 0

		for text in ("e4", "definitely unknown"):
			dispatched.clear()
			field.focus_count = 0
			board_focus_calls = 0
			field.value = text
			field.enter(event)
			assert board_focus_calls == 0
			assert field.focus_count == 1
			if text == "e4":
				assert field.value == ""
				assert len(dispatched) == 1
			else:
				assert field.value == text
				assert dispatched == []

		assert adapter._history.recall("", previous=True) == "e4"
	finally:
		modules.pop(module_name, None)
