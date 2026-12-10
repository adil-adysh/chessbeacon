"""Tests for engine catalogue, hardware compatibility and Stockfish provider."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
from globalPlugins.accessibleLichess.accessible_lichess.engine.catalogue import EngineCatalogue
from globalPlugins.accessibleLichess.accessible_lichess.engine.download import EngineHttpClient
from globalPlugins.accessibleLichess.accessible_lichess.engine.hardware import (
	explain_asset_selection,
	rank_compatible_assets,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import HostHardwareInfo
from globalPlugins.accessibleLichess.accessible_lichess.engine.providers.stockfish import StockfishProvider


def _mock_releases_payload() -> list[dict]:
	return [
		{
			"tag_name": "sf_20_rc1",
			"name": "Stockfish 20 RC1",
			"prerelease": True,
			"draft": False,
			"published_at": "2026-12-01T00:00:00Z",
			"html_url": "https://github.com/official-stockfish/Stockfish/releases/tag/sf_20_rc1",
			"assets": [
				{
					"name": "stockfish-windows-x86-64.zip",
					"browser_download_url": "https://github.com/official-stockfish/Stockfish/releases/download/sf_20_rc1/stockfish-windows-x86-64.zip",
					"size": 50000000,
					"digest": "sha256:" + "a" * 64,
				}
			],
		},
		{
			"tag_name": "sf_19_draft",
			"name": "Draft",
			"prerelease": False,
			"draft": True,
			"assets": [],
		},
		{
			"tag_name": "sf_19",
			"name": "Stockfish 19",
			"prerelease": False,
			"draft": False,
			"published_at": "2026-10-01T00:00:00Z",
			"html_url": "https://github.com/official-stockfish/Stockfish/releases/tag/sf_19",
			"assets": [
				{
					"name": "stockfish-windows-x86-64-avx2.zip",
					"browser_download_url": "https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-windows-x86-64-avx2.zip",
					"size": 84000000,
					"digest": "sha256:" + "1" * 64,
				},
				{
					"name": "stockfish-windows-x86-64.zip",
					"browser_download_url": "https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-windows-x86-64.zip",
					"size": 85000000,
					"digest": "sha256:" + "2" * 64,
				},
				{
					"name": "stockfish-windows-arm64.zip",
					"browser_download_url": "https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-windows-arm64.zip",
					"size": 80000000,
					"digest": "sha256:" + "3" * 64,
				},
				{
					"name": "stockfish-ubuntu-x86-64.tar",
					"browser_download_url": "https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-ubuntu-x86-64.tar",
					"size": 80000000,
				},
			],
		},
	]


def test_stockfish_provider_excludes_drafts_and_prereleases_and_prefers_universal():
	payload = _mock_releases_payload()

	def handler(request: httpx.Request) -> httpx.Response:
		return httpx.Response(200, content=json.dumps(payload).encode("utf-8"))

	async def run() -> None:
		client = EngineHttpClient(transport=httpx.MockTransport(handler))
		try:
			provider = StockfishProvider()
			releases = await provider.list_releases(client)
			assert len(releases) == 1
			rel = releases[0]
			assert rel.version == "19"
			assert rel.release_tag == "sf_19"
			assert rel.license_name == "GPL-3.0-only"

			x64_host = HostHardwareInfo(os_name="windows", native_arch="x86_64", process_arch="x86_64")
			selected_x64 = provider.select_compatible_asset(rel, x64_host)
			assert selected_x64 is not None
			assert selected_x64.name == "stockfish-windows-x86-64.zip"
			assert selected_x64.is_universal is True
			assert selected_x64.sha256_digest == "2" * 64

			arm_host = HostHardwareInfo(os_name="windows", native_arch="arm64", process_arch="arm64")
			selected_arm = provider.select_compatible_asset(rel, arm_host)
			assert selected_arm is not None
			assert selected_arm.name == "stockfish-windows-arm64.zip"
		finally:
			await client.aclose()

	asyncio.run(run())


def test_stockfish_provider_handles_future_asset_names_and_missing_compatible():
	payload = [
		{
			"tag_name": "sf_21",
			"name": "Stockfish 21",
			"prerelease": False,
			"draft": False,
			"assets": [
				{
					"name": "sf_21_win64_universal.zip",
					"browser_download_url": "https://github.com/official-stockfish/Stockfish/releases/download/sf_21/sf_21_win64_universal.zip",
					"size": 90000000,
				},
			],
		}
	]

	def handler(_request: httpx.Request) -> httpx.Response:
		return httpx.Response(200, content=json.dumps(payload).encode("utf-8"))

	async def run() -> None:
		client = EngineHttpClient(transport=httpx.MockTransport(handler))
		try:
			provider = StockfishProvider()
			releases = await provider.list_releases(client)
			assert len(releases) == 1
			x64_host = HostHardwareInfo(os_name="windows", native_arch="x86_64", process_arch="x86_64")
			asset = provider.select_compatible_asset(releases[0], x64_host)
			assert asset is not None
			assert asset.name == "sf_21_win64_universal.zip"

			linux_host = HostHardwareInfo(os_name="linux", native_arch="x86_64", process_arch="x86_64")
			assert rank_compatible_assets(releases[0].assets, linux_host) == []
			assert "No compatible" in explain_asset_selection(None, linux_host)
		finally:
			await client.aclose()

	asyncio.run(run())


def test_engine_catalogue_caches_releases_for_offline_browsing(tmp_path: Path):
	cache_file = tmp_path / "catalogue_cache.json"
	payload = [_mock_releases_payload()[2]]

	def handler(_request: httpx.Request) -> httpx.Response:
		return httpx.Response(200, content=json.dumps(payload).encode("utf-8"))

	async def run() -> None:
		now = [1000.0]
		cat = EngineCatalogue(cache_file, ttl_seconds=60.0, clock=lambda: now[0])
		assert cat.cached_releases("stockfish").releases == ()
		client = EngineHttpClient(transport=httpx.MockTransport(handler))
		try:
			snap = await cat.refresh_provider("stockfish", client)
			assert len(snap.releases) == 1
			assert not snap.stale
		finally:
			await client.aclose()

		# Reload offline from disk after TTL expires: still browsable, marked stale.
		now[0] = 2000.0
		cat2 = EngineCatalogue(cache_file, ttl_seconds=60.0, clock=lambda: now[0])
		cached = cat2.cached_releases("stockfish")
		assert len(cached.releases) == 1
		assert cached.releases[0].version == "19"
		assert cached.stale is True

	asyncio.run(run())


def test_lc0_provider_discovers_releases_and_prefers_cpu_build():
	from globalPlugins.accessibleLichess.accessible_lichess.engine.providers.lc0 import Lc0Provider

	payload = [
		{
			"tag_name": "v0.33.0-rc0",
			"name": "v0.33.0-rc0",
			"prerelease": True,
			"draft": False,
			"assets": [],
		},
		{
			"tag_name": "v0.32.1",
			"name": "v0.32.1",
			"prerelease": False,
			"draft": False,
			"assets": [
				{
					"name": "lc0-v0.32.1-windows-gpu-nvidia-cuda12.zip",
					"browser_download_url": "https://github.com/LeelaChessZero/lc0/releases/download/v0.32.1/lc0-v0.32.1-windows-gpu-nvidia-cuda12.zip",
					"size": 581970338,
					"digest": "sha256:" + "4" * 64,
				},
				{
					"name": "lc0-v0.32.1-windows-cpu-dnnl.zip",
					"browser_download_url": "https://github.com/LeelaChessZero/lc0/releases/download/v0.32.1/lc0-v0.32.1-windows-cpu-dnnl.zip",
					"size": 24001097,
					"digest": "sha256:" + "5" * 64,
				},
				{
					"name": "lc0-v0.32.1-windows-cpu-openblas.zip",
					"browser_download_url": "https://github.com/LeelaChessZero/lc0/releases/download/v0.32.1/lc0-v0.32.1-windows-cpu-openblas.zip",
					"size": 23818982,
					"digest": "sha256:" + "6" * 64,
				},
			],
		},
	]

	def handler(_request: httpx.Request) -> httpx.Response:
		return httpx.Response(200, content=json.dumps(payload).encode("utf-8"))

	async def run() -> None:
		client = EngineHttpClient(transport=httpx.MockTransport(handler))
		try:
			provider = Lc0Provider()
			releases = await provider.list_releases(client)
			assert len(releases) == 1
			rel = releases[0]
			assert rel.version == "0.32.1"
			assert rel.display_name == "Leela Chess Zero 0.32.1"
			assert rel.license_name == "GPL-3.0-only"

			x64_host = HostHardwareInfo(os_name="windows", native_arch="x86_64", process_arch="x86_64")
			selected = provider.select_compatible_asset(rel, x64_host)
			assert selected is not None
			assert selected.name == "lc0-v0.32.1-windows-cpu-dnnl.zip"
			assert selected.sha256_digest == "5" * 64
			assert "CPU" in provider.explain_asset_selection(selected, x64_host)
		finally:
			await client.aclose()

	asyncio.run(run())

	cat = EngineCatalogue()
	assert [p.provider_id for p in cat.providers()] == ["stockfish", "lc0"]
