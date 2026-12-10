from pathlib import Path

from scripts.check_architecture import (
	check_concurrency_boundaries,
	check_package_identity,
	check_process_safety_contracts,
	check_source_boundaries,
	check_vendor_paths,
	check_workspace_contracts,
	find_import_cycles,
)

PACKAGE = "addon/globalPlugins/accessibleLichess/accessible_lichess"


def test_event_sha_normalization_skips_empty_and_zero_refs() -> None:
	from scripts.check_architecture import _normalize_base_ref

	assert _normalize_base_ref(None) is None
	assert _normalize_base_ref("") is None
	assert _normalize_base_ref("   ") is None
	assert _normalize_base_ref("0" * 40) is None
	assert _normalize_base_ref("0a7bab08") == "0a7bab08"


def test_existing_architecture_sources_respect_import_boundaries() -> None:
	assert check_source_boundaries(
		{
			f"{PACKAGE}/chess_core/board.py": "import chess\n",
			f"{PACKAGE}/application/commands.py": "from ..chess_core.board import parse_square\n",
			f"{PACKAGE}/policies/service.py": "from ..application.diagnostics import DiagnosticEvent\n",
			f"{PACKAGE}/ui/workspace_dialog.py": "import wx\n",
			f"{PACKAGE}/engine/service.py": "import chess.engine\n",
			"addon/globalPlugins/accessibleLichess/infrastructure/logging_diagnostics.py": (
				"from ..accessible_lichess.application.diagnostics import DiagnosticEvent\n"
			),
		}
	) == []


def test_domain_cannot_import_application_infrastructure_or_presentation() -> None:
	violations = check_source_boundaries(
		{
			f"{PACKAGE}/chess_core/board.py": "from ..application.workspace import PositionRef\n",
			f"{PACKAGE}/engine/branch.py": "from ..infrastructure.storage import Store\n",
			f"{PACKAGE}/policies/capabilities.py": "from ..presentation.speech import Announcement\n",
		}
	)

	assert {violation.code for violation in violations} == {"domain-import"}


def test_application_cannot_import_ui_nvdas_or_concrete_network_clients() -> None:
	violations = check_source_boundaries(
		{
			f"{PACKAGE}/application/commands.py": "import wx\n",
			f"{PACKAGE}/application/position_sources.py": "from ..lichess.client import LichessClient\n",
			f"{PACKAGE}/application/analysis_jobs.py": "from ..lichess.transport import HTTPTransport\n",
			f"{PACKAGE}/application/workspace.py": "from NVDAObjects.IAccessible import IAccessible\n",
		}
	)

	assert len(violations) == 4
	assert all(violation.code == "application-import" for violation in violations)


def test_application_cannot_import_the_native_accessible_list_adapter() -> None:
	violations = check_source_boundaries({
		f"{PACKAGE}/application/broadcast_browser.py": (
			"from ..ui.accessible_list import AccessibleListAdapter\n"
		),
	})

	assert [violation.code for violation in violations] == ["application-import"]


def test_policy_cannot_depend_on_wx_or_dialog_modules() -> None:
	violations = check_source_boundaries(
		{
			f"{PACKAGE}/policies/service.py": "from ..ui.workspace_dialog import ChessDialog\n",
			f"{PACKAGE}/policies/decisions.py": "import wx\n",
		}
	)

	assert len(violations) == 2
	assert all(violation.code == "policy-ui-import" for violation in violations)


def test_ui_cannot_assign_to_authoritative_private_state() -> None:
	violations = check_source_boundaries(
		{
			f"{PACKAGE}/ui/workspace_dialog.py": (
				"self._session._history = []\n"
				"self._session._board.clear()\n"
				"self._session._board.push(move)\n"
				"self._session._history[0] = move\n"
				"self._focused_square = 'e4'\n"
			),
		}
	)

	assert len(violations) == 4
	assert all(violation.code == "ui-state-mutation" for violation in violations)


def test_ui_sound_events_must_use_shared_presentation_planner() -> None:
	violations = check_source_boundaries({
		f"{PACKAGE}/ui/spectator_dialogs.py": "cue = plan_move_sounds(records, context, preferences)\n",
	})

	assert [violation.code for violation in violations] == ["ui-sound-classification"]


def test_engine_workers_cannot_import_or_mutate_ui_objects() -> None:
	violations = check_source_boundaries(
		{
			f"{PACKAGE}/engine/service.py": (
				"import wx\n"
				"def publish(dialog):\n"
				"\tdialog.SetLabel('ready')\n"
				"\tself._dialog.SetLabel('ready')\n"
			),
		}
	)

	assert len(violations) == 3
	assert {violation.code for violation in violations} == {"engine-ui-access"}


def test_infrastructure_cannot_import_ui_adapters() -> None:
	violations = check_source_boundaries(
		{
			"addon/globalPlugins/accessibleLichess/infrastructure/cache.py": (
				"from ..accessible_lichess.ui.main_menu import MainMenuDialog\n"
			),
			f"{PACKAGE}/lichess/client.py": "from ..ui.workspace_dialog import ChessDialog\n",
		}
	)

	assert len(violations) == 2
	assert all(violation.code == "infrastructure-ui-import" for violation in violations)


def test_other_production_packages_keep_nvda_and_wx_imports_in_ui_adapters() -> None:
	violations = check_source_boundaries(
		{
			f"{PACKAGE}/controller/controller.py": "import wx\n",
			f"{PACKAGE}/presentation/speech.py": "from addonHandler import initTranslation\n",
		}
	)

	assert len(violations) == 2
	assert all(violation.code == "core-ui-import" for violation in violations)


def test_import_cycle_detection_finds_internal_cycle() -> None:
	cycles = find_import_cycles(
		{
			f"{PACKAGE}/application/first.py": "from . import second\n",
			f"{PACKAGE}/application/second.py": "from . import first\n",
		}
	)

	assert cycles == [("accessible_lichess.application.first", "accessible_lichess.application.second")]


def test_import_cycle_detection_ignores_type_checking_only_edges() -> None:
	cycles = find_import_cycles(
		{
			f"{PACKAGE}/application/source.py": (
				"from typing import TYPE_CHECKING\n"
				"if TYPE_CHECKING:\n"
				"\tfrom . import workspace\n"
			),
			f"{PACKAGE}/application/workspace.py": "from . import source\n",
		}
	)

	assert cycles == []


def test_import_cycle_detection_keeps_runtime_else_edge_of_type_checking_guard() -> None:
	cycles = find_import_cycles(
		{
			f"{PACKAGE}/application/source.py": (
				"from typing import TYPE_CHECKING\n"
				"if TYPE_CHECKING:\n"
				"\tpass\n"
			"else:\n"
			"\tfrom . import workspace\n"
			),
			f"{PACKAGE}/application/workspace.py": "from . import source\n",
		}
	)

	assert cycles == [("accessible_lichess.application.source", "accessible_lichess.application.workspace")]


def test_workspace_contracts_keep_square_activation_and_real_move_owner_routed() -> None:
	paths = [
		f"{PACKAGE}/application/workspace.py",
		f"{PACKAGE}/application/board_workspace.py",
		f"{PACKAGE}/ui/workspace_dialog.py",
	]
	sources = {path: Path(path).read_text(encoding="utf-8") for path in paths}

	assert check_workspace_contracts(sources) == []


def test_vendor_change_paths_are_rejected() -> None:
	violations = check_vendor_paths(
		[
			"addon/globalPlugins/accessibleLichess/accessible_lichess/vendor/chess/__init__.py",
			"addon/globalPlugins/accessibleLichess/accessible_lichess/application/workspace.py",
		]
	)

	assert len(violations) == 1
	assert violations[0].code == "vendor-modified"


def test_addon_package_and_metadata_identity_are_preserved(tmp_path) -> None:
	(tmp_path / "buildVars.py").write_text(
		'addon_info = AddonInfo(addon_name="accessibleLichess")\n', encoding="utf-8"
	)
	(tmp_path / "manifest.ini.tpl").write_text("name = {addon_name}\n", encoding="utf-8")
	package = tmp_path / "addon/globalPlugins/accessibleLichess"
	(package / "accessible_lichess").mkdir(parents=True)
	(package / "__init__.py").write_text('__all__ = ["GlobalPlugin"]\n', encoding="utf-8")
	(package / "accessible_lichess/__init__.py").write_text("", encoding="utf-8")

	assert check_package_identity(tmp_path) == []

	(tmp_path / "buildVars.py").write_text(
		'addon_info = AddonInfo(addon_name="ChessBeacon")\n', encoding="utf-8"
	)
	violations = check_package_identity(tmp_path)
	assert len(violations) == 1
	assert violations[0].code == "addon-identity"


def test_only_the_owned_runtime_module_may_create_or_run_an_event_loop() -> None:
	violations = check_concurrency_boundaries(
		{
			f"{PACKAGE}/ui/workspace_dialog.py": (
				"import asyncio\n\n"
				"def open_board():\n"
				"    asyncio.run(coro())\n"
			),
			f"{PACKAGE}/lichess/gateway.py": (
				"def serve(loop):\n"
				"    loop.run_forever()\n"
			),
			f"{PACKAGE}/application/runtime.py": (
				"import asyncio\n\n"
				"def start():\n"
				"    loop = asyncio.new_event_loop()\n"
				"    loop.run_forever()\n"
			),
		}
	)

	assert [violation.code for violation in violations if violation.code == "event-loop-ownership"] == [
		"event-loop-ownership",
		"event-loop-ownership",
	]
	assert all(
		violation.path.endswith(("workspace_dialog.py", "gateway.py"))
		for violation in violations
		if violation.code == "event-loop-ownership"
	)


def test_raw_thread_creation_above_the_budget_is_rejected() -> None:
	over_budget = "import threading\n" + "".join(
		f"threading.Thread(target=work, name='t{index}')\n" for index in range(15)
	)
	at_budget = "import threading\n" + "".join(
		f"threading.Thread(target=work, name='t{index}')\n" for index in range(1)
	)
	sources = {
		f"{PACKAGE}/ui/workspace_dialog.py": over_budget,
		f"{PACKAGE}/ui/main_thread_watchdog.py": at_budget,
		f"{PACKAGE}/application/new_service.py": "import threading\nthreading.Thread(target=work)\n",
	}
	violations = check_concurrency_boundaries(sources)

	codes = {(violation.code, violation.path.rsplit("/", 1)[-1]) for violation in violations}
	assert ("raw-thread-budget", "workspace_dialog.py") in codes
	assert ("raw-thread-budget", "new_service.py") in codes
	assert ("raw-thread-budget", "main_thread_watchdog.py") not in codes


def test_to_thread_use_above_the_budget_is_rejected() -> None:
	from scripts.check_architecture import _TO_THREAD_BUDGET

	assert _TO_THREAD_BUDGET == {
		"accessible_lichess/application/blocking.py": 1,
		"accessible_lichess/application/broadcast_browser.py": 1,
		"accessible_lichess/lichess/repositories.py": 1,
	}, "only the blocking fallback and the two bounded PGN file writes may use to_thread"
	at_budget = "import asyncio\nasync def call():\n    await asyncio.to_thread(work)\n"
	over_budget = at_budget + "async def extra():\n    await asyncio.to_thread(work)\n"
	sources = {
		f"{PACKAGE}/application/blocking.py": at_budget,
		f"{PACKAGE}/application/broadcast_browser.py": at_budget,
		f"{PACKAGE}/lichess/repositories.py": at_budget,
		f"{PACKAGE}/lichess/new_service.py": at_budget,
	}
	violations = check_concurrency_boundaries(sources)

	codes = {(violation.code, violation.path.rsplit("/", 1)[-1]) for violation in violations}
	assert ("to-thread-budget", "new_service.py") in codes
	assert ("to-thread-budget", "blocking.py") not in codes
	assert ("to-thread-budget", "broadcast_browser.py") not in codes
	assert ("to-thread-budget", "repositories.py") not in codes

	for allowed in ("application/blocking.py", "application/broadcast_browser.py",
			"lichess/repositories.py"):
		over = check_concurrency_boundaries({f"{PACKAGE}/{allowed}": over_budget})
		assert any(violation.code == "to-thread-budget" for violation in over), allowed


def test_new_thread_pool_executors_are_rejected() -> None:
	engine_source = (
		"from concurrent.futures import ThreadPoolExecutor\n"
		"executor = ThreadPoolExecutor(max_workers=1)\n"
	)
	new_pool = (
		"import concurrent.futures\n"
		"pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)\n"
	)
	violations = check_concurrency_boundaries(
		{
			f"{PACKAGE}/engine/service.py": engine_source,
			f"{PACKAGE}/lichess/new_service.py": new_pool,
		}
	)
	codes = {(violation.code, violation.path.rsplit("/", 1)[-1]) for violation in violations}
	assert ("thread-pool-budget", "new_service.py") in codes
	assert ("thread-pool-budget", "service.py") not in codes


def test_process_safety_contracts_reject_ui_native_db_and_blocking_future_waits() -> None:
	violations = check_process_safety_contracts(
		{
			f"{PACKAGE}/ui/my_games_dialog.py": (
				"import redb\n"
				"def bad(future):\n"
				"\treturn future.result()\n"
			),
		}
	)
	codes = {violation.code for violation in violations}
	assert "ui-native-db" in codes
	assert "ui-blocking-future-wait" in codes
