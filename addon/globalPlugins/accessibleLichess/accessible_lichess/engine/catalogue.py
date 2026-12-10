"""Extensible engine catalogue with offline-browsable release metadata cache."""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .download import EngineHttpClient
from .models import EngineRelease, ReleaseAsset
from .providers import EngineProvider, Lc0Provider, StockfishProvider

log = logging.getLogger(__name__)

DEFAULT_CACHE_TTL_SECONDS = 6 * 3600  # 6 hours


@dataclass(frozen=True)
class CatalogueSnapshot:
	provider_id: str
	releases: tuple[EngineRelease, ...]
	fetched_at: float | None
	stale: bool


def _serialize_release(release: EngineRelease) -> dict[str, Any]:
	return {
		"provider_id": release.provider_id,
		"version": release.version,
		"release_tag": release.release_tag,
		"display_name": release.display_name,
		"published_at": release.published_at,
		"is_prerelease": release.is_prerelease,
		"is_draft": release.is_draft,
		"source_url": release.source_url,
		"license_name": release.license_name,
		"release_notes_url": release.release_notes_url,
		"assets": [
			{
				"name": asset.name,
				"download_url": asset.download_url,
				"size_bytes": asset.size_bytes,
				"sha256_digest": asset.sha256_digest,
				"platform": asset.platform,
				"architecture": asset.architecture,
				"build_variant": asset.build_variant,
				"is_universal": asset.is_universal,
				"recommended_score": asset.recommended_score,
			}
			for asset in release.assets
		],
	}


def _deserialize_release(data: dict[str, Any]) -> EngineRelease | None:
	try:
		assets = tuple(
			ReleaseAsset(
				name=str(item["name"]),
				download_url=str(item["download_url"]),
				size_bytes=int(item["size_bytes"]) if item.get("size_bytes") is not None else None,
				sha256_digest=str(item["sha256_digest"]) if item.get("sha256_digest") else None,
				platform=str(item["platform"]),
				architecture=str(item["architecture"]),
				build_variant=str(item["build_variant"]),
				is_universal=bool(item.get("is_universal", False)),
				recommended_score=int(item.get("recommended_score", 0)),
			)
			for item in data.get("assets", ())
			if isinstance(item, dict)
		)
		return EngineRelease(
			provider_id=str(data["provider_id"]),
			version=str(data["version"]),
			release_tag=str(data["release_tag"]),
			display_name=str(data["display_name"]),
			published_at=str(data["published_at"]) if data.get("published_at") else None,
			is_prerelease=bool(data.get("is_prerelease", False)),
			is_draft=bool(data.get("is_draft", False)),
			source_url=str(data["source_url"]) if data.get("source_url") else None,
			license_name=str(data["license_name"]) if data.get("license_name") else None,
			release_notes_url=str(data["release_notes_url"]) if data.get("release_notes_url") else None,
			assets=assets,
		)
	except (KeyError, TypeError, ValueError):
		return None


class EngineCatalogue:
	"""Registry of downloadable engine providers and cached release metadata."""

	def __init__(
		self,
		cache_path: Path | None = None,
		*,
		providers: tuple[EngineProvider, ...] | None = None,
		ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
		clock: Any = time.time,
	) -> None:
		self._cache_path = cache_path
		self._ttl_seconds = ttl_seconds
		self._clock = clock
		self._providers: dict[str, EngineProvider] = {}
		for provider in (providers if providers is not None else (StockfishProvider(), Lc0Provider())):
			self.register_provider(provider)
		self._cache: dict[str, tuple[float, tuple[EngineRelease, ...]]] = {}
		if self._cache_path is not None:
			self._load_cache()

	def register_provider(self, provider: EngineProvider) -> None:
		self._providers[provider.provider_id] = provider

	def providers(self) -> tuple[EngineProvider, ...]:
		return tuple(self._providers.values())

	def get_provider(self, provider_id: str) -> EngineProvider | None:
		return self._providers.get(provider_id)

	def cached_releases(self, provider_id: str) -> CatalogueSnapshot:
		entry = self._cache.get(provider_id)
		if entry is None:
			return CatalogueSnapshot(
				provider_id=provider_id,
				releases=(),
				fetched_at=None,
				stale=True,
			)
		fetched_at, releases = entry
		stale = (self._clock() - fetched_at) > self._ttl_seconds
		return CatalogueSnapshot(
			provider_id=provider_id,
			releases=releases,
			fetched_at=fetched_at,
			stale=stale,
		)

	async def refresh_provider(
		self,
		provider_id: str,
		http_client: EngineHttpClient,
		*,
		include_prereleases: bool = False,
	) -> CatalogueSnapshot:
		provider = self._providers.get(provider_id)
		if provider is None:
			raise KeyError(f"Unknown engine provider: {provider_id}")
		releases = await provider.list_releases(
			http_client,
			include_prereleases=include_prereleases,
		)
		now = float(self._clock())
		self._cache[provider_id] = (now, releases)
		self._save_cache()
		return CatalogueSnapshot(
			provider_id=provider_id,
			releases=releases,
			fetched_at=now,
			stale=False,
		)

	def _load_cache(self) -> None:
		if self._cache_path is None or not self._cache_path.exists():
			return
		try:
			raw = json.loads(self._cache_path.read_text(encoding="utf-8"))
		except (OSError, UnicodeDecodeError, json.JSONDecodeError):
			log.warning("Could not read engine catalogue cache; starting with empty cache")
			return
		if not isinstance(raw, dict) or raw.get("schema_version") != 1:
			return
		entries = raw.get("providers")
		if not isinstance(entries, dict):
			return
		for provider_id, entry in entries.items():
			if not isinstance(entry, dict):
				continue
			fetched_at = entry.get("fetched_at")
			raw_releases = entry.get("releases")
			if not isinstance(fetched_at, (int, float)) or not isinstance(raw_releases, list):
				continue
			parsed: list[EngineRelease] = []
			for item in raw_releases:
				if isinstance(item, dict):
					rel = _deserialize_release(item)
					if rel is not None:
						parsed.append(rel)
			self._cache[str(provider_id)] = (float(fetched_at), tuple(parsed))

	def _save_cache(self) -> None:
		if self._cache_path is None:
			return
		self._cache_path.parent.mkdir(parents=True, exist_ok=True)
		payload = {
			"schema_version": 1,
			"providers": {
				provider_id: {
					"fetched_at": fetched_at,
					"releases": [_serialize_release(r) for r in releases],
				}
				for provider_id, (fetched_at, releases) in self._cache.items()
			},
		}
		tmp_path = self._cache_path.with_suffix(".json.tmp")
		try:
			tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
			os.replace(tmp_path, self._cache_path)
		except OSError:
			log.warning("Could not persist engine catalogue cache", exc_info=True)
			try:
				if tmp_path.exists():
					tmp_path.unlink()
			except OSError:
				pass
