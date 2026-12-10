"""Integration tests for EngineManagerController, transactional install and navigation."""

from __future__ import annotations

import hashlib
import io
import json
import os
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.blocking import BlockingWorker
from globalPlugins.accessibleLichess.accessible_lichess.application.engine_manager import (
	EngineManagerController,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.engine.catalogue import EngineCatalogue
from globalPlugins.accessibleLichess.accessible_lichess.engine.download import EngineHttpClient
from globalPlugins.accessibleLichess.accessible_lichess.engine.installation import EngineInstaller
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	EngineHealth,
	EngineRole,
	InstallState,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.providers.stockfish import StockfishProvider
from globalPlugins.accessibleLichess.accessible_lichess.engine.registry import EngineRegistry
from globalPlugins.accessibleLichess.accessible_lichess.engine.selection import EngineSelectionService
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import PolicyError
from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_manager_view import (
	available_actions_for_selection,
	format_installed_engine_item,
)
from globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import (
	MAIN_MENU_ENTRIES,
	Activity,
	context_help_text,
)


def _build_fake_stockfish_zip() -> tuple[bytes, str]:
	buf = io.BytesIO()
	with zipfile.ZipFile(buf, "w") as zf:
		zf.writestr("stockfish/stockfish-windows-x86-64.exe", b"MZ-fake-stockfish")
		zf.writestr("stockfish/COPYING.txt", b"GPL-3.0")
	raw = buf.getvalue()
	return raw, hashlib.sha256(raw).hexdigest()


class _FakeUciOption:
	def __init__(self, opt_type: str, default=None, minimum=None, maximum=None, var=None):
		self.type = opt_type
		self.default = default
		self.min = minimum
		self.max = maximum
		self.var = var


class _FakeUciEngine:
	def __init__(self):
		self.id = {"name": "Stockfish 19", "author": "Stockfish developers"}
		self.options = {
			"Threads": _FakeUciOption("spin", 1, 1, 1024),
			"Hash": _FakeUciOption("spin", 16, 1, 33554432),
			"MultiPV": _FakeUciOption("spin", 1, 1, 500),
			"UCI_ShowWDL": _FakeUciOption("check", False),
		}
		self.quit_called = False

	def ping(self) -> None:
		return None

	def quit(self) -> None:
		self.quit_called = True

	def close(self) -> None:
		self.quit_called = True


def _wait_until(predicate, timeout: float = 5.0) -> None:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return
		time.sleep(0.02)
	raise AssertionError("Timed out waiting for condition")


def test_main_menu_contains_chess_engines_before_settings():
	activities = [entry.activity for entry in MAIN_MENU_ENTRIES]
	assert Activity.CHESS_ENGINES in activities
	assert activities.index(Activity.CHESS_ENGINES) < activities.index(Activity.SETTINGS)
	assert "Stockfish" in context_help_text(Activity.CHESS_ENGINES)


def test_engine_manager_install_test_and_shutdown_flow(tmp_path: Path, monkeypatch):
	archive_bytes, sha = _build_fake_stockfish_zip()
	releases_json = [
		{
			"tag_name": "sf_19",
			"name": "Stockfish 19",
			"prerelease": False,
			"draft": False,
			"assets": [
				{
					"name": "stockfish-windows-x86-64.zip",
					"browser_download_url": "https://objects.githubusercontent.com/sf_19.zip",
					"size": len(archive_bytes),
					"digest": f"sha256:{sha}",
				}
			],
		}
	]

	def handler(request: httpx.Request) -> httpx.Response:
		if "releases" in str(request.url):
			return httpx.Response(200, content=json.dumps(releases_json).encode("utf-8"))
		return httpx.Response(
			200,
			headers={"content-length": str(len(archive_bytes))},
			content=archive_bytes,
		)

	monkeypatch.setattr(
		"globalPlugins.accessibleLichess.accessible_lichess.engine.validation._default_uci_factory",
		lambda _cmd, *, timeout: _FakeUciEngine(),
	)

	runtime = ApplicationRuntime()
	runtime.start(wait=True)
	worker = BlockingWorker("test-engines", capacity=4)
	worker.start()
	http_client = EngineHttpClient(transport=httpx.MockTransport(handler))
	registry = EngineRegistry(tmp_path / "engines")
	selection = EngineSelectionService(registry)
	catalogue = EngineCatalogue(tmp_path / "engines" / "catalogue_cache.json")
	installer = EngineInstaller(registry)

	controller = EngineManagerController(
		registry=registry,
		selection=selection,
		catalogue=catalogue,
		installer=installer,
		http_client=http_client,
		runtime=runtime,
		blocking_worker=worker,
	)

	try:
		controller.start_refresh_catalogue("stockfish")
		_wait_until(lambda: not controller.snapshot().operation.active and len(catalogue.cached_releases("stockfish").releases) == 1)

		release = catalogue.cached_releases("stockfish").releases[0]
		asset = release.assets[0]
		controller.start_install("stockfish", release, asset)
		_wait_until(
			lambda: controller.snapshot().operation.state is InstallState.INSTALLED
			and len(controller.snapshot().installations) == 1
		)

		installed = controller.snapshot().installations[0]
		assert installed.managed is True
		assert installed.health is EngineHealth.READY
		assert installed.uci_name == "Stockfish 19"
		assert installed.capabilities is not None
		assert "UCI_ShowWDL" in installed.capabilities.advertised_options
		assert Path(installed.executable_path).exists()
		assert (Path(installed.install_dir) / "installation.json").exists()
		assert (Path(installed.install_dir) / "stockfish" / "COPYING.txt").exists()

		controller.set_default(installed.installation_id, EngineRole.ANALYSIS)
		label = format_installed_engine_item(
			installed,
			default_analysis_id=installed.installation_id,
			default_opponent_id=None,
		)
		assert "default analysis engine" in label

		actions = available_actions_for_selection(
			installed,
			operation_active=False,
			default_analysis_id=installed.installation_id,
			default_opponent_id=None,
		)
		assert actions.can_set_default_analysis is False
		assert actions.can_set_default_opponent is True
	finally:
		controller.shutdown()
		runtime.add_shutdown_hook("http", http_client.aclose)
		runtime.add_shutdown_hook("worker", worker.aclose)
		report = runtime.shutdown(timeout=3.0)
		assert report.clean is True


def test_engine_manager_defers_validation_under_competitive_policy(tmp_path: Path):
	exe = tmp_path / "custom.exe"
	exe.write_bytes(b"MZ-custom")
	runtime = ApplicationRuntime()
	runtime.start(wait=True)
	worker = BlockingWorker("test-engines-policy", capacity=4)
	worker.start()
	http_client = EngineHttpClient(transport=httpx.MockTransport(lambda _r: httpx.Response(404)))
	registry = EngineRegistry(tmp_path / "engines")
	selection = EngineSelectionService(registry)
	catalogue = EngineCatalogue(providers=(StockfishProvider(),))
	installer = EngineInstaller(registry)

	def deny_probe() -> None:
		raise PolicyError("Competitive game active")

	controller = EngineManagerController(
		registry=registry,
		selection=selection,
		catalogue=catalogue,
		installer=installer,
		http_client=http_client,
		runtime=runtime,
		blocking_worker=worker,
		authorize_probe=deny_probe,
	)

	try:
		controller.start_add_external_engine(exe, display_name="Custom UCI")
		_wait_until(lambda: not controller.snapshot().operation.active)
		inst = controller.snapshot().installations[0]
		assert inst.health is EngineHealth.VALIDATION_PENDING
		assert inst.capability_status == "pending_policy"
	finally:
		controller.shutdown()
		runtime.add_shutdown_hook("http", http_client.aclose)
		runtime.add_shutdown_hook("worker", worker.aclose)
		runtime.shutdown(timeout=3.0)


@pytest.mark.skipif(
	os.environ.get("CHESSBEACON_LIVE_STOCKFISH_TEST") != "1",
	reason="Opt-in live Stockfish download & execution test (set CHESSBEACON_LIVE_STOCKFISH_TEST=1)",
)
def test_live_stockfish_download_install_and_uci(tmp_path: Path):
	runtime = ApplicationRuntime()
	runtime.start(wait=True)
	worker = BlockingWorker("live-stockfish", capacity=4)
	http_client = EngineHttpClient()
	registry = EngineRegistry(tmp_path / "engines")
	selection = EngineSelectionService(registry)
	catalogue = EngineCatalogue(tmp_path / "engines" / "catalogue_cache.json")
	installer = EngineInstaller(registry)
	controller = EngineManagerController(
		registry=registry,
		selection=selection,
		catalogue=catalogue,
		installer=installer,
		http_client=http_client,
		runtime=runtime,
		blocking_worker=worker,
	)
	try:
		controller.start_refresh_catalogue("stockfish")
		_wait_until(lambda: not controller.snapshot().operation.active, timeout=30.0)
		releases = catalogue.cached_releases("stockfish").releases
		assert releases, "Expected at least one official Stockfish release"
		latest = releases[0]
		asset = catalogue.get_provider("stockfish").select_compatible_asset(latest, controller.host)
		assert asset is not None
		controller.start_install("stockfish", latest, asset)
		_wait_until(lambda: not controller.snapshot().operation.active, timeout=180.0)
		snap = controller.snapshot()
		assert snap.operation.state is InstallState.INSTALLED, snap.operation.error
		assert len(snap.installations) == 1
		inst = snap.installations[0]
		assert inst.health is EngineHealth.READY
		assert inst.uci_name is not None
	finally:
		controller.shutdown()
		runtime.add_shutdown_hook("http", http_client.aclose)
		runtime.add_shutdown_hook("worker", worker.aclose)
		runtime.shutdown(timeout=5.0)


def test_policy_service_active_competitive_game_ids_probe_guard():
	from globalPlugins.accessibleLichess.accessible_lichess.policies.service import PolicyService

	policy = PolicyService()
	# Property access (not method call) must work when empty and when active.
	assert not policy.active_competitive_game_ids
	policy.register_active_competitive_game("game123")
	assert bool(policy.active_competitive_game_ids) is True
