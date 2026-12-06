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


def test_spectator_account_actions_use_the_public_workspace_contract() -> None:
	source = (UI / "spectator_dialogs.py").read_text(encoding="utf-8")
	assert "_online_account" not in source
	assert "_online_oauth" not in source
	assert "_connect_lichess" not in source
	assert "_disconnect_lichess" not in source
	assert "connect_account()" in source
	assert "workspace.disconnect_account" in source
	assert "authenticated_client()" in source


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


def test_command_submission_clears_and_restores_edit_focus_for_every_outcome():
	from types import SimpleNamespace

	class Field:
		value = "line 1(4)"
		focused = False

		def GetValue(self):
			return self.value

		def ChangeValue(self, value):
			self.value = value

		def SetFocus(self):
			self.focused = True

	for filename, method in (("workspace_dialog.py", "_on_command_enter"), ("spectator_dialogs.py", "_on_command")):
		tree = ast.parse((UI / filename).read_text(encoding="utf-8"))
		handler = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == method)
		for accepted in (True, False):
			namespace = {"wx": SimpleNamespace(CommandEvent=object)}
			exec(compile(ast.Module(body=[handler], type_ignores=[]), filename, "exec"), namespace)  # noqa: S102 - local handler fixture
			field = Field()
			messages = []
			remembered = []
			history = SimpleNamespace(reset_navigation=lambda: None, remember=remembered.append)
			dialog = SimpleNamespace(
				command_input=field, _command_history=history, _announce=messages.append, _execute_command=object(),
			)

			def execute(text, _dispatch, accepted=accepted, field=field):
				assert text == "line 1(4)"
				assert field.value == ""
				return SimpleNamespace(accepted=accepted, clear_input=False, message="Command result")

			namespace["execute_board_command"] = execute
			event = SimpleNamespace(StopPropagation=lambda: None, Skip=lambda _: None)
			namespace[method](dialog, event)
			assert field.value == "" and field.focused
			assert messages == ["Command result"]
			assert remembered == (["line 1(4)"] if accepted else [])
