from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ArchitectureViolation:
	code: str
	path: str
	message: str
	line: int | None = None


_ADDON_PREFIX = "globalPlugins.accessibleLichess."
_UI_RUNTIME_MODULES = (
	"wx",
	"gui",
	"globalPluginHandler",
	"scriptHandler",
	"NVDAObjects",
	"NVDAHelper",
	"addonHandler",
	"braille",
	"speech",
	"config",
	"api",
	"controlTypes",
	"eventHandler",
	"inputCore",
	"keyboardHandler",
	"languageHandler",
	"logHandler",
	"tones",
	"ui",
	"winUser",
)
_INTERNAL_UI_MODULE = "accessible_lichess.ui"
_PRESENTATION_MODULE = "accessible_lichess.presentation"
_INFRASTRUCTURE_MODULE = "accessible_lichess.infrastructure"
_APPLICATION_MODULE = "accessible_lichess.application"
_CONCRETE_NETWORK_MODULES = (
	"accessible_lichess.lichess.auth",
	"accessible_lichess.lichess.broadcast_stream",
	"accessible_lichess.lichess.broadcasts",
	"accessible_lichess.lichess.challenges",
	"accessible_lichess.lichess.client",
	"accessible_lichess.lichess.game_history",
	"accessible_lichess.lichess.games",
	"accessible_lichess.lichess.spectator",
	"accessible_lichess.lichess.spectator_stream",
	"accessible_lichess.lichess.tournament_watch",
	"accessible_lichess.lichess.transport",
	"urllib.request",
	"http.client",
	"requests",
	"httpx",
)
_AUTHORITATIVE_FIELDS = {
	"board",
	"_board",
	"history",
	"_history",
	"moves",
	"_moves",
	"revision",
	"_revision",
	"state",
	"_state",
	"status",
	"_status",
	"cursor",
	"_cursor",
	"records",
	"_records",
	"active_games",
	"_active_games",
}
_AUTHORITATIVE_OWNERS = {
	"session",
	"_session",
	"game",
	"_game",
	"source",
	"_source",
	"controller",
	"_controller",
	"offline_game",
	"_offline_game",
	"online_game",
	"_online_game",
	"spectator",
	"_spectator",
}
_MUTATING_METHODS = {
	"add",
	"append",
	"apply_mirror",
	"apply_transform",
	"clear",
	"clear_board",
	"clear_stack",
	"discard",
	"extend",
	"insert",
	"mirror",
	"pop",
	"push",
	"push_san",
	"push_uci",
	"remove",
	"remove_piece_at",
	"reset_board",
	"setdefault",
	"set_board_fen",
	"set_castling_fen",
	"set_epd",
	"set_fen",
	"set_piece_at",
	"update",
}
_UI_OBJECT_NAMES = {
	"control",
	"dialog",
	"panel",
	"window",
	"widget",
}

#: The only module allowed to create or run an event loop.
_OWNED_LOOP_MODULE = "accessible_lichess/application/runtime.py"

#: Event-loop entry points that would create a second loop or block a thread.
_FORBIDDEN_EVENT_LOOP_CALLS = frozenset({
	"asyncio.run",
	"asyncio.Runner",
	"asyncio.new_event_loop",
	"asyncio.get_event_loop",
	"run_until_complete",
	"run_forever",
})

#: Raw ``threading.Thread``/``threading.Timer`` creations that still exist while
#: services migrate to the runtime. This is a ratchet: new background work must
#: go through ``application.runtime`` (asyncio tasks) or ``application.lifecycle``
#: (tracked workers), and these numbers may only go down.
_RAW_THREAD_BUDGET: dict[str, int] = {
	"accessible_lichess/application/blocking.py": 1,
	"accessible_lichess/application/broadcast_ports.py": 1,
	"accessible_lichess/application/lifecycle.py": 1,
	"accessible_lichess/application/runtime.py": 1,
	"accessible_lichess/engine/exploration.py": 2,
	"accessible_lichess/engine/service.py": 3,
	"accessible_lichess/lichess/broadcast_stream.py": 1,
	"accessible_lichess/lichess/gateway.py": 1,
	"accessible_lichess/lichess/spectator_stream.py": 1,
	"accessible_lichess/lichess/streaming/retirement.py": 1,
	"accessible_lichess/lichess/streams.py": 2,
	"accessible_lichess/lichess/tournament_watch.py": 2,
	"accessible_lichess/sessions/broadcast_round.py": 1,
	"accessible_lichess/ui/main_thread_watchdog.py": 1,
	"accessible_lichess/ui/sound_player.py": 1,
	"accessible_lichess/ui/spectator_dialogs.py": 5,
	"accessible_lichess/ui/workspace_dialog.py": 8,

}

#: ``asyncio.to_thread`` calls: short, bounded native work that must not run on
#: the loop. The runtime shuts the default executor down with a bounded wait, but
#: a ``to_thread`` around a blocking read would still hide an uninterruptible
#: call, so new uses are refused unless this budget (and the documentation in
#: ``docs/async_runtime_architecture.md``) is updated deliberately.
#:
#: The only remaining use is the *fallback* in ``application/blocking.py``: a
#: composition without an application runtime has no owned worker, so the
#: coroutine paths fall back to the loop's default executor. Every production
#: composition owns two worker threads instead (see ``BlockingContexts``), so
#: redb transactions and Credential Manager calls no longer create default
#: executor threads, and no repository, auth or account module calls
#: ``to_thread`` at all.
_TO_THREAD_BUDGET: dict[str, int] = {
	"accessible_lichess/application/blocking.py": 1,
	# The broadcast round export's atomic file write: one bounded local write with
	# no network, awaited inside the coroutine that owns the export, so cancelling
	# the task cannot leave a half-written file (the writer replaces the
	# destination only after the temporary file is complete). A third owned
	# blocking context is not justified for a single user-initiated file action.
	"accessible_lichess/application/broadcast_browser.py": 1,
	# ``GameExportRepository.save_pgn_async``: the same bounded atomic write for
	# *save PGN*, which used to run the download and the write together on a
	# worker thread. One call, one file, no network.
	"accessible_lichess/lichess/repositories.py": 1,
}

#: ``ThreadPoolExecutor`` pools that are still justified. A pool cannot be
#: cancelled mid-function, and its threads outlive the work, so the only
#: retained pool is the engine's single UCI worker (a subprocess with blocking
#: pipes). New pools are refused; use the runtime or ``application.lifecycle``.
_THREAD_POOL_BUDGET: dict[str, int] = {
	"accessible_lichess/engine/service.py": 1,
}


def _normalize_path(path: str | Path) -> str:
	return str(path).replace("\\", "/").lstrip("./")


def _module_name_for_path(path: str | Path) -> str | None:
	parts = _normalize_path(path).split("/")
	if not parts or parts[0] != "addon" or len(parts) < 3:
		return None
	package_parts = parts[1:-1]
	if parts[-1] == "__init__.py":
		module_parts = [*package_parts, "__init__"]
	else:
		module_parts = [*package_parts, Path(parts[-1]).stem]
	return ".".join(module_parts)


def _local_module_name(module_name: str) -> str:
	if module_name.startswith(_ADDON_PREFIX):
		return module_name[len(_ADDON_PREFIX):]
	return module_name


def _resolve_import(module_name: str, level: int, imported_name: str | None = None) -> str:
	if level == 0:
		base = imported_name or ""
	else:
		module_parts = module_name.split(".")
		package_parts = module_parts[:-1]
		remove_count = level - 1
		base_parts = package_parts[: max(0, len(package_parts) - remove_count)]
		if imported_name:
			base_parts.append(imported_name)
		base = ".".join(base_parts)
	return base


def _is_under(module_name: str, prefixes: Iterable[str]) -> bool:
	local_name = _local_module_name(module_name)
	return any(local_name == prefix or local_name.startswith(prefix + ".") for prefix in prefixes)


def _is_concrete_network_client(module_name: str) -> bool:
	local_name = _local_module_name(module_name)
	if local_name == "accessible_lichess.lichess":
		return True
	return _is_under(local_name, _CONCRETE_NETWORK_MODULES)


def _import_targets(
	source: str, module_name: str, *, runtime_only: bool = False
) -> list[tuple[int, str]]:
	tree = ast.parse(source)
	targets: list[tuple[int, str]] = []

	def visit(node: ast.AST, type_checking_only: bool = False) -> None:
		if runtime_only and isinstance(node, ast.If) and _is_type_checking_test(node.test):
			visit(node.test, type_checking_only)
			for child in node.body:
				visit(child, True)
			for child in node.orelse:
				visit(child, type_checking_only)
			return
		if not (runtime_only and type_checking_only):
			if isinstance(node, ast.Import):
				targets.extend((node.lineno, alias.name) for alias in node.names)
			elif isinstance(node, ast.ImportFrom):
				base = _resolve_import(module_name, node.level, node.module)
				for alias in node.names:
					if alias.name == "*":
						targets.append((node.lineno, base))
					else:
						targets.append((node.lineno, f"{base}.{alias.name}" if base else alias.name))
		for child in ast.iter_child_nodes(node):
			visit(child, type_checking_only)

	visit(tree)
	return targets


def _is_type_checking_test(test: ast.expr) -> bool:
	return (
		isinstance(test, ast.Name) and test.id == "TYPE_CHECKING"
	) or (
		isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
	)


def _is_domain_path(path: str) -> bool:
	local_path = _normalize_path(path).split("accessible_lichess/", maxsplit=1)
	if len(local_path) != 2:
		return False
	module_path = local_path[1]
	return (
		module_path.startswith("chess_core/")
		or module_path in {"engine/branch.py", "engine/models.py", "policies/capabilities.py"}
	)


def _is_application_path(path: str) -> bool:
	return "/accessible_lichess/application/" in f"/{_normalize_path(path)}"


def _is_policy_path(path: str) -> bool:
	return "/accessible_lichess/policies/" in f"/{_normalize_path(path)}"


def _is_ui_path(path: str) -> bool:
	return "/accessible_lichess/ui/" in f"/{_normalize_path(path)}"


def _is_engine_path(path: str) -> bool:
	return "/accessible_lichess/engine/" in f"/{_normalize_path(path)}"


def _is_infrastructure_path(path: str) -> bool:
	normalized = f"/{_normalize_path(path)}"
	return "/globalPlugins/accessibleLichess/infrastructure/" in normalized or any(
		f"/accessible_lichess/{package}/" in normalized
		for package in ("infrastructure", "lichess", "offline", "sessions")
	)


def _is_other_core_path(path: str) -> bool:
	normalized = _normalize_path(path)
	if not normalized.startswith("addon/globalPlugins/accessibleLichess/"):
		return False
	if normalized.endswith("/nvda_integration.py") or _is_ui_path(normalized):
		return False
	return not any((
		_is_domain_path(normalized),
		_is_application_path(normalized),
		_is_policy_path(normalized),
		_is_engine_path(normalized),
		_is_infrastructure_path(normalized),
	))


def _attribute_chain(expression: ast.expr) -> list[str]:
	chain: list[str] = []
	while isinstance(expression, (ast.Attribute, ast.Subscript)):
		if isinstance(expression, ast.Attribute):
			chain.append(expression.attr)
			expression = expression.value
		else:
			expression = expression.value
	if isinstance(expression, ast.Name):
		chain.append(expression.id)
	return list(reversed(chain))


def _is_ui_object_chain(chain: list[str]) -> bool:
	if not chain:
		return False
	root = chain[0].lower()
	if root in _UI_OBJECT_NAMES or any(root.endswith(f"_{name}") for name in _UI_OBJECT_NAMES):
		return True
	return any(
		part.lower().strip("_") in _UI_OBJECT_NAMES
		or any(part.lower().endswith(f"_{name}") for name in _UI_OBJECT_NAMES)
		for part in chain[1:]
	)


def _private_state_mutations(source: str) -> list[tuple[int, str]]:
	tree = ast.parse(source)
	violations: list[tuple[int, str]] = []

	def check_target(target: ast.expr) -> None:
		if isinstance(target, ast.Attribute) and target.attr in _AUTHORITATIVE_FIELDS:
			chain = _attribute_chain(target.value)
			if _has_authoritative_owner(chain):
				violations.append((target.lineno, target.attr))
		elif isinstance(target, ast.Subscript):
			chain = _attribute_chain(target.value)
			field = next((part for part in reversed(chain) if part in _AUTHORITATIVE_FIELDS), None)
			if field is not None and _has_authoritative_owner(chain):
				violations.append((target.lineno, field))
		elif isinstance(target, (ast.Tuple, ast.List)):
			for child in target.elts:
				check_target(child)

	for node in ast.walk(tree):
		if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
			targets = node.targets if isinstance(node, ast.Assign) else [node.target]
			for target in targets:
				check_target(target)
		elif isinstance(node, ast.Delete):
			for target in node.targets:
				check_target(target)
		elif (
			isinstance(node, ast.Call)
			and isinstance(node.func, ast.Attribute)
			and node.func.attr in _MUTATING_METHODS
		):
			chain = _attribute_chain(node.func.value)
			if _has_authoritative_owner(chain) and any(
				part in _AUTHORITATIVE_FIELDS for part in chain
			):
				violations.append((node.lineno, node.func.attr))
	return violations


def _has_authoritative_owner(chain: list[str]) -> bool:
	if chain and chain[0] == "self":
		chain = chain[1:]
	return any(part in _AUTHORITATIVE_OWNERS for part in chain)


def _engine_ui_mutations(source: str) -> list[tuple[int, str]]:
	tree = ast.parse(source)
	violations: list[tuple[int, str]] = []
	for node in ast.walk(tree):
		if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
			targets = node.targets if isinstance(node, ast.Assign) else [node.target]
			for target in targets:
				if isinstance(target, ast.Attribute) and _is_ui_object_chain(_attribute_chain(target.value)):
					violations.append((target.lineno, target.attr))
		elif (
			isinstance(node, ast.Call)
			and isinstance(node.func, ast.Attribute)
			and _is_ui_object_chain(_attribute_chain(node.func.value))
		):
			violations.append((node.lineno, node.func.attr))
	return violations


def find_import_cycles(sources: Mapping[str, str]) -> list[tuple[str, ...]]:
	module_paths: dict[str, str] = {}
	for path in sources:
		module_name = _module_name_for_path(path)
		if module_name is None:
			continue
		node = _local_module_name(module_name.removesuffix(".__init__"))
		module_paths[node] = _normalize_path(path)

	graph: dict[str, set[str]] = {node: set() for node in module_paths}
	known_modules = tuple(sorted(module_paths, key=len, reverse=True))
	for path, source in sources.items():
		module_name = _module_name_for_path(path)
		if module_name is None:
			continue
		source_node = _local_module_name(module_name.removesuffix(".__init__"))
		try:
			imports = _import_targets(source, module_name, runtime_only=True)
		except SyntaxError:
			continue
		for _line, target in imports:
			local_target = _local_module_name(target)
			dependency = next(
				(
					candidate for candidate in known_modules
					if local_target == candidate or local_target.startswith(candidate + ".")
				),
				None,
			)
			if dependency is not None:
				graph[source_node].add(dependency)

	state: dict[str, int] = {}
	stack: list[str] = []
	cycles: set[tuple[str, ...]] = set()

	def visit(node: str) -> None:
		state[node] = 1
		stack.append(node)
		for dependency in sorted(graph[node]):
			if state.get(dependency, 0) == 0:
				visit(dependency)
			elif state.get(dependency) == 1:
				cycle = stack[stack.index(dependency):]
				rotations = [tuple(cycle[index:] + cycle[:index]) for index in range(len(cycle))]
				cycles.add(min(rotations))
		stack.pop()
		state[node] = 2

	for node in sorted(graph):
		if state.get(node, 0) == 0:
			visit(node)

	return sorted(cycles)


def check_source_boundaries(sources: Mapping[str, str]) -> list[ArchitectureViolation]:
	violations: list[ArchitectureViolation] = []
	for path, source in sources.items():
		normalized_path = _normalize_path(path)
		module_name = _module_name_for_path(normalized_path)
		if module_name is None:
			continue
		try:
			imports = _import_targets(source, module_name)
			if _is_ui_path(normalized_path):
				for line, name in _ui_sound_classification_calls(source):
					violations.append(ArchitectureViolation(
						"ui-sound-classification", normalized_path,
						f"UI code must route semantic moves through the shared sound presenter, not {name}().", line,
					))
				for line, field in _private_state_mutations(source):
					violations.append(ArchitectureViolation(
						"ui-state-mutation", normalized_path,
						f"UI code mutates authoritative field or collection operation {field!r}.", line,
					))
			if _is_engine_path(normalized_path):
				for line, name in _engine_ui_mutations(source):
					violations.append(ArchitectureViolation(
						"engine-ui-access", normalized_path,
						f"Engine code accesses UI object member {name!r}.", line,
					))
		except SyntaxError as error:
			violations.append(ArchitectureViolation(
				"source-parse", normalized_path, "Python source could not be parsed.", error.lineno,
			))
			continue

		for line, target in imports:
			if _is_other_core_path(normalized_path) and _is_under(
				target, (*_UI_RUNTIME_MODULES, _INTERNAL_UI_MODULE)
			):
				violations.append(ArchitectureViolation(
					"core-ui-import", normalized_path,
					f"Non-UI production code imports NVDA or UI module {target!r}.", line,
				))
			if _is_domain_path(normalized_path) and _is_under(
			target,
			(
				* _UI_RUNTIME_MODULES,
				_APPLICATION_MODULE,
				_INFRASTRUCTURE_MODULE,
				_PRESENTATION_MODULE,
				_INTERNAL_UI_MODULE,
				"infrastructure",
			),
			):
				violations.append(ArchitectureViolation(
					"domain-import", normalized_path,
					f"Domain code imports forbidden module {target!r}.", line,
				))
			if _is_application_path(normalized_path) and (
				_is_under(target, (*_UI_RUNTIME_MODULES, _INTERNAL_UI_MODULE, _PRESENTATION_MODULE, _INFRASTRUCTURE_MODULE))
				or _is_concrete_network_client(target)
				or _is_under(target, ("infrastructure",))
			):
				violations.append(ArchitectureViolation(
					"application-import", normalized_path,
					f"Application code imports forbidden adapter or runtime module {target!r}.", line,
				))
			if _is_policy_path(normalized_path) and not _is_domain_path(normalized_path) and _is_under(
				target, (*_UI_RUNTIME_MODULES, _INTERNAL_UI_MODULE, _PRESENTATION_MODULE)
			):
				violations.append(ArchitectureViolation(
					"policy-ui-import", normalized_path,
					f"Policy code imports UI module {target!r}.", line,
				))
			if _is_engine_path(normalized_path) and _is_under(
				target, (*_UI_RUNTIME_MODULES, _INTERNAL_UI_MODULE)
			):
				violations.append(ArchitectureViolation(
					"engine-ui-access", normalized_path,
					f"Engine code imports UI module {target!r}.", line,
				))
			if _is_infrastructure_path(normalized_path) and _is_under(
				target, (*_UI_RUNTIME_MODULES, _INTERNAL_UI_MODULE)
			):
				violations.append(ArchitectureViolation(
					"infrastructure-ui-import", normalized_path,
					f"Infrastructure code imports UI module {target!r}.", line,
				))
			if _is_under(target, ("sqlite3",)):
				violations.append(ArchitectureViolation(
					"sqlite-forbidden", normalized_path,
					"Runtime add-on code must not import sqlite3 (missing from NVDA embedded Python).", line,
				))
			if _is_under(target, ("redb",)) and not normalized_path.endswith("/lichess/persistent_store.py"):
				violations.append(ArchitectureViolation(
					"redb-boundary", normalized_path,
					"Only accessible_lichess.lichess.persistent_store may import redb.", line,
				))
		if normalized_path.endswith("/lichess/persistent_store.py"):
			top_tree = ast.parse(source)
			for node in top_tree.body:
				if isinstance(node, (ast.Import, ast.ImportFrom)):
					mod = (
						node.module
						if isinstance(node, ast.ImportFrom) and node.module
						else ""
					)
					names = [a.name for a in node.names] if isinstance(node, ast.Import) else [mod]
					if any(_is_under(n, ("redb",)) for n in names if n):
						violations.append(ArchitectureViolation(
							"redb-top-level-import", normalized_path,
							"persistent_store must import redb lazily inside initialization rather than at module top level.",
							node.lineno,
						))
	module_paths = {
		_local_module_name(module.removesuffix(".__init__")): _normalize_path(source_path)
		for source_path in sources
		if (module := _module_name_for_path(source_path)) is not None
	}
	for cycle in find_import_cycles(sources):
		first = cycle[0]
		path = module_paths.get(first, first)
		closed_cycle = " -> ".join((*cycle, first))
		violations.append(ArchitectureViolation(
			"import-cycle", path, f"Internal module import cycle detected: {closed_cycle}."
		))
	return violations


def _ui_sound_classification_calls(source: str) -> list[tuple[int, str]]:
	"""Keep chess move-to-cue mapping out of individual dialogs."""
	tree = ast.parse(source)
	classifier_names = {"_cue_for_move", "plan_move_sounds"}
	return [
		(node.lineno, node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id)
		for node in ast.walk(tree)
		if isinstance(node, ast.Call)
		and (
			(isinstance(node.func, ast.Name) and node.func.id in classifier_names)
			or (isinstance(node.func, ast.Attribute) and node.func.attr in classifier_names)
		)
	]


def _dotted_call_name(func: ast.expr) -> str:
	chain = _attribute_chain(func)
	return ".".join(chain)


def _event_loop_violations(source: str, path: str) -> list[tuple[int, str]]:
	"""Detect code that would create or run a second event loop."""
	if path.endswith(_OWNED_LOOP_MODULE):
		return []
	tree = ast.parse(source)
	found: list[tuple[int, str]] = []
	for node in ast.walk(tree):
		if not isinstance(node, ast.Call):
			continue
		name = _dotted_call_name(node.func)
		short = name.rsplit(".", maxsplit=1)[-1]
		full = f"asyncio.{short}" if name.startswith("asyncio.") else short
		if full in _FORBIDDEN_EVENT_LOOP_CALLS:
			found.append((node.lineno, full))
	return found


def _raw_thread_count(source: str) -> int:
	"""Count direct ``threading.Thread``/``threading.Timer`` constructions."""
	tree = ast.parse(source)
	total = 0
	for node in ast.walk(tree):
		if not isinstance(node, ast.Call):
			continue
		func = node.func
		if (
			isinstance(func, ast.Attribute)
			and func.attr in {"Thread", "Timer"}
			and isinstance(func.value, ast.Name)
			and func.value.id == "threading"
		):
			total += 1
	return total


def _budget_key(path: str) -> str:
	normalized = _normalize_path(path)
	marker = "addon/globalPlugins/accessibleLichess/"
	if normalized.startswith(marker):
		return normalized[len(marker):]
	return normalized


def _to_thread_count(source: str) -> int:
	"""Count ``asyncio.to_thread(...)`` calls."""
	tree = ast.parse(source)
	total = 0
	for node in ast.walk(tree):
		if not isinstance(node, ast.Call):
			continue
		func = node.func
		if (
			isinstance(func, ast.Attribute)
			and func.attr == "to_thread"
			and isinstance(func.value, ast.Name)
			and func.value.id == "asyncio"
		):
			total += 1
	return total


def _thread_pool_count(source: str) -> int:
	"""Count ``ThreadPoolExecutor(...)`` constructions (bare or module-qualified)."""
	tree = ast.parse(source)
	total = 0
	for node in ast.walk(tree):
		if not isinstance(node, ast.Call):
			continue
		func = node.func
		if (
			isinstance(func, ast.Name) and func.id == "ThreadPoolExecutor"
		) or (isinstance(func, ast.Attribute) and func.attr == "ThreadPoolExecutor"):
			total += 1
	return total


def check_concurrency_boundaries(sources: Mapping[str, str]) -> list[ArchitectureViolation]:
	"""Enforce one owned event loop and shrinking thread/executor budgets."""
	violations: list[ArchitectureViolation] = []
	for path, source in sources.items():
		normalized = _normalize_path(path)
		try:
			for line, name in _event_loop_violations(source, normalized):
				violations.append(ArchitectureViolation(
					"event-loop-ownership", normalized,
					f"Only accessible_lichess.application.runtime may own the event loop; found {name}().",
					line,
				))
			count = _raw_thread_count(source)
			to_thread_count = _to_thread_count(source)
			thread_pool_count = _thread_pool_count(source)
		except SyntaxError:
			continue
		key = _budget_key(normalized)
		budget = _RAW_THREAD_BUDGET.get(key, 0)
		if count > budget:
			violations.append(ArchitectureViolation(
				"raw-thread-budget", normalized,
				f"Module creates {count} raw threads but the migration budget is {budget}. "
				"Route new background work through application.runtime or application.lifecycle.",
			))
		to_thread_budget = _TO_THREAD_BUDGET.get(key, 0)
		if to_thread_count > to_thread_budget:
			violations.append(ArchitectureViolation(
				"to-thread-budget", normalized,
				f"Module uses asyncio.to_thread {to_thread_count} times but the budget is "
				f"{to_thread_budget}. Only short, bounded native calls are allowed off the loop; "
				"document the call and raise the budget deliberately (docs/async_runtime_architecture.md).",
			))
		thread_pool_budget = _THREAD_POOL_BUDGET.get(key, 0)
		if thread_pool_count > thread_pool_budget:
			violations.append(ArchitectureViolation(
				"thread-pool-budget", normalized,
				f"Module creates {thread_pool_count} ThreadPoolExecutor(s) but the budget is "
				f"{thread_pool_budget}. A pool cannot cancel a running function; use the runtime "
				"or application.lifecycle instead (docs/async_runtime_architecture.md).",
			))
	return violations


def check_workspace_contracts(sources: Mapping[str, str]) -> list[ArchitectureViolation]:
	"""Keep source binding and protected real-move ownership at application boundaries."""
	workspace_path = "addon/globalPlugins/accessibleLichess/accessible_lichess/application/workspace.py"
	board_path = "addon/globalPlugins/accessibleLichess/accessible_lichess/application/board_workspace.py"
	ui_path = "addon/globalPlugins/accessibleLichess/accessible_lichess/ui/workspace_dialog.py"
	violations: list[ArchitectureViolation] = []
	workspace_tree = ast.parse(sources.get(workspace_path, ""))
	workspace_types = {
		node.name for node in workspace_tree.body if isinstance(node, ast.ClassDef)
	}
	if not {"WorkspaceSourceBinding", "WorkspaceAvailability"} <= workspace_types:
		violations.append(ArchitectureViolation(
			"workspace-contract", workspace_path,
			"Workspace source binding and availability must remain explicit application contracts.",
		))

	board_tree = ast.parse(sources.get(board_path, ""))
	board_class = next(
		(node for node in board_tree.body if isinstance(node, ast.ClassDef) and node.name == "BoardWorkspaceSession"),
		None,
	)
	methods = {
		node.name: node for node in board_class.body if isinstance(node, ast.FunctionDef)
	} if board_class is not None else {}
	owner_calls = [
		node for node in ast.walk(methods.get("submit_real_move", ast.Module(body=[], type_ignores=[])))
		if isinstance(node, ast.Call)
		and isinstance(node.func, ast.Attribute)
		and node.func.attr == "submit_move"
	]
	if not {"set_position_source", "availability", "dispatch", "submit_real_move"} <= methods.keys() or not owner_calls:
		violations.append(ArchitectureViolation(
			"workspace-move-owner", board_path,
			"Protected workspace moves must dispatch through the installed MoveSubmitter owner.",
		))

	ui_tree = ast.parse(sources.get(ui_path, ""))
	ui_class = next(
		(node for node in ui_tree.body if isinstance(node, ast.ClassDef) and node.name == "ChessDialog"),
		None,
	)
	activation = next(
		(node for node in ui_class.body if isinstance(node, ast.FunctionDef) and node.name == "_activate_square"),
		None,
	) if ui_class is not None else None
	activation_calls = [
		node.func.attr for node in ast.walk(activation or ast.Module(body=[], type_ignores=[]))
		if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
	]
	if "dispatch" not in activation_calls or any(
		name in {"submit_real_move", "_submit_offline_real_move"} for name in activation_calls
	):
		violations.append(ArchitectureViolation(
			"ui-move-dispatch", ui_path,
			"Board square activation must use the workspace dispatcher and must not submit moves directly.",
		))
	if "capability_allowed" in sources.get(ui_path, ""):
		violations.append(ArchitectureViolation(
			"ui-policy-grant", ui_path,
			"UI code must not implement capability policy decisions.",
		))
	return violations


def check_vendor_paths(paths: Iterable[str | Path]) -> list[ArchitectureViolation]:
	vendor_prefix = "addon/globalPlugins/accessibleLichess/accessible_lichess/vendor/chess/"
	return [
		ArchitectureViolation("vendor-modified", _normalize_path(path), "Vendored python-chess must remain untouched.")
		for path in paths
		if _normalize_path(path).startswith(vendor_prefix)
	]


def check_package_identity(repo_root: Path) -> list[ArchitectureViolation]:
	issues: list[str] = []
	build_vars = repo_root / "buildVars.py"
	try:
		tree = ast.parse(build_vars.read_text(encoding="utf-8"))
		name = next(
			ast.literal_eval(keyword.value)
			for node in ast.walk(tree)
			if isinstance(node, ast.Call)
			and isinstance(node.func, ast.Name)
			and node.func.id == "AddonInfo"
			for keyword in node.keywords
			if keyword.arg == "addon_name"
		)
	except (OSError, StopIteration, SyntaxError, ValueError):
		name = None
	if name != "accessibleLichess":
		issues.append("buildVars.py must keep addon_name='accessibleLichess'")

	manifest = repo_root / "manifest.ini.tpl"
	try:
		manifest_text = manifest.read_text(encoding="utf-8")
	except OSError:
		manifest_text = ""
	if not re.search(r"(?m)^name\s*=\s*\{addon_name\}\s*$", manifest_text):
		issues.append("manifest.ini.tpl must continue to derive its name from addon_name")

	package_root = repo_root / "addon/globalPlugins/accessibleLichess"
	for required in (
		package_root / "__init__.py",
		package_root / "accessible_lichess/__init__.py",
	):
		if not required.is_file():
			issues.append(f"required compatibility package is missing: {required.relative_to(repo_root)}")
	if issues:
		return [ArchitectureViolation("addon-identity", "buildVars.py", "; ".join(issues))]
	return []


def _git_paths(repo_root: Path, *arguments: str) -> list[str]:
	result = subprocess.run(
		["git", *arguments], cwd=repo_root, check=True, capture_output=True, text=True,
	)
	return [line for line in result.stdout.splitlines() if line]


def _normalize_base_ref(base_ref: str | None) -> str | None:
	"""Treat empty and all-zero event SHAs as 'no base comparison'."""
	if base_ref is None:
		return None
	value = base_ref.strip()
	if not value or set(value) <= {"0"}:
		return None
	return value


def check_vendor_changes(repo_root: Path, base_ref: str | None = None) -> list[ArchitectureViolation]:
	paths = set(_git_paths(repo_root, "diff", "--name-only", "HEAD"))
	paths.update(_git_paths(
		repo_root, "ls-files", "--others", "--exclude-standard",
		"--", "addon/globalPlugins/accessibleLichess/accessible_lichess/vendor/chess",
	))
	if base_ref:
		try:
			_git_paths(repo_root, "rev-parse", "--verify", base_ref)
		except subprocess.CalledProcessError as error:
			raise ValueError(f"unknown architecture-check base ref: {base_ref}") from error
		paths.update(_git_paths(repo_root, "diff", "--name-only", f"{base_ref}...HEAD"))
	return check_vendor_paths(paths)


def _runtime_sources(repo_root: Path) -> dict[str, str]:
	plugin_root = repo_root / "addon/globalPlugins/accessibleLichess"
	paths = [
		*plugin_root.rglob("*.py"),
	]
	return {
		path.relative_to(repo_root).as_posix(): path.read_text(encoding="utf-8")
		for path in paths
		if "vendor" not in path.parts and "__pycache__" not in path.parts
	}


def check_process_safety_contracts(sources: Mapping[str, str]) -> list[ArchitectureViolation]:
	"""Enforce Phase 3 NVDA process-safety and ownership invariants statically."""
	violations: list[ArchitectureViolation] = []
	for path, source in sorted(sources.items()):
		normalized = _normalize_path(path)
		if not normalized.startswith("addon/globalPlugins/accessibleLichess/"):
			continue
		is_ui = _is_ui_path(normalized) or normalized.endswith("/nvda_integration.py")
		if is_ui:
			for lineno, target in _import_targets(source, _module_name_for_path(normalized) or "", runtime_only=True):
				if _is_under(target, ("redb", "sqlite3", "zoneinfo")) or (
					target.endswith("PersistentLichessStore")
					and not normalized.endswith("/nvda_integration.py")
				):
					violations.append(ArchitectureViolation(
						"ui-native-db", normalized,
						f"UI module must not import native database module {target!r}.",
						lineno,
					))
			try:
				tree = ast.parse(source)
			except SyntaxError:
				continue
			for node in ast.walk(tree):
				# Never synchronously wait on Futures / Tasks in UI handlers
				if (
					isinstance(node, ast.Call)
					and isinstance(node.func, ast.Attribute)
					and node.func.attr == "result"
					and isinstance(node.func.value, ast.Name)
					and ("future" in node.func.value.id.lower() or "submission" in node.func.value.id.lower())
				):
					violations.append(ArchitectureViolation(
						"ui-blocking-future-wait", normalized,
						"UI modules must not synchronously block on Future/Submission .result().",
						node.lineno,
					))

	# Verify nvda_integration passes defer_store_open=True to LichessPlatform
	nvda_path = "addon/globalPlugins/accessibleLichess/nvda_integration.py"
	nvda_source = sources.get(nvda_path, "")
	if nvda_source:
		nvda_tree = ast.parse(nvda_source)
		found_deferred = any(
			isinstance(node, ast.Call)
			and isinstance(node.func, ast.Name)
			and node.func.id == "LichessPlatform"
			and any(
				kw.arg == "defer_store_open"
				and isinstance(kw.value, ast.Constant)
				and kw.value.value is True
				for kw in node.keywords
			)
			for node in ast.walk(nvda_tree)
		)
		if not found_deferred:
			violations.append(ArchitectureViolation(
				"ui-deferred-store-open", nvda_path,
				"GlobalPlugin must construct LichessPlatform with defer_store_open=True so redb initializes off NVDA's UI thread.",
			))

	# Verify repositories and MyGamesController never call listener(...) directly inside self._lock
	for rel_path in (
		"addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/repositories.py",
		"addon/globalPlugins/accessibleLichess/accessible_lichess/application/my_games.py",
	):
		src = sources.get(rel_path, "")
		if not src:
			continue
		tree = ast.parse(src)
		for node in ast.walk(tree):
			if isinstance(node, ast.With) and node.items:
				lock_src = ast.unparse(node.items[0].context_expr)
				if "_lock" in lock_src:
					for sub in ast.walk(node):
						if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "listener":
							violations.append(ArchitectureViolation(
								"lock-held-listener", rel_path,
								"Repository/controller must not invoke subscribers inside self._lock.",
								sub.lineno,
							))

	# Verify OfficialBroadcastsDialog does not unconditionally poll refresh_account() on its 250ms timer
	bcast_ui = "addon/globalPlugins/accessibleLichess/accessible_lichess/ui/broadcast_dialog.py"
	bcast_src = sources.get(bcast_ui, "")
	if bcast_src:
		tree = ast.parse(bcast_src)
		for node in ast.walk(tree):
			if isinstance(node, ast.FunctionDef) and node.name == "_poll_round_stream":
				for stmt in node.body:
					for sub in ast.walk(stmt):
						if (
							isinstance(sub, ast.Call)
							and isinstance(sub.func, ast.Attribute)
							and sub.func.attr == "refresh_account"
							and isinstance(stmt, ast.Assign)
						):
							violations.append(ArchitectureViolation(
								"broadcast-account-polling", bcast_ui,
								"_poll_round_stream must not unconditionally poll refresh_account() on the 250ms timer.",
								sub.lineno,
							))
	return violations


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description="Check ChessBeacon's enforced architecture boundaries.")
	parser.add_argument("--base-ref", help="Compare vendored chess changes against this Git ref.")
	args = parser.parse_args(argv)
	repo_root = Path(__file__).resolve().parents[1]
	base_ref = _normalize_base_ref(args.base_ref)
	sources = _runtime_sources(repo_root)
	violations = check_source_boundaries(sources)
	violations.extend(check_concurrency_boundaries(sources))
	violations.extend(check_process_safety_contracts(sources))
	violations.extend(check_workspace_contracts(sources))
	violations.extend(check_package_identity(repo_root))
	try:
		violations.extend(check_vendor_changes(repo_root, base_ref))
	except (OSError, subprocess.CalledProcessError, ValueError) as error:
		print(f"Architecture check could not inspect Git changes: {error}", file=sys.stderr)
		return 2
	if violations:
		for violation in violations:
			location = f"{violation.path}:{violation.line}" if violation.line is not None else violation.path
			print(f"{location}: [{violation.code}] {violation.message}", file=sys.stderr)
		return 1
	print("Architecture boundaries passed.")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
