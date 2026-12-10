"""Official Stockfish release provider."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..download import EngineHttpClient, normalize_sha256_digest
from ..hardware import explain_asset_selection as _explain_asset_selection
from ..hardware import rank_compatible_assets
from ..models import EngineRelease, HostHardwareInfo, ReleaseAsset

STOCKFISH_REPO_URL = "https://github.com/official-stockfish/Stockfish"
STOCKFISH_DOWNLOAD_URL = "https://stockfishchess.org/download/"
STOCKFISH_RELEASES_API = "https://api.github.com/repos/official-stockfish/Stockfish/releases"
STOCKFISH_LATEST_API = "https://api.github.com/repos/official-stockfish/Stockfish/releases/latest"
STOCKFISH_ALLOWED_HOSTS: tuple[str, ...] = (
	"api.github.com",
	"github.com",
	"objects.githubusercontent.com",
	"release-assets.githubusercontent.com",
)
_ISA_MARKERS = ("avx512", "vnni", "avx2", "bmi2", "sse41", "popcnt", "dotprod", "neon")


def _extract_version(tag_name: str, release_name: str | None) -> str:
	for candidate in (tag_name, release_name or ""):
		match = re.search(r"(\d+(?:\.\d+)*)", candidate)
		if match:
			return match.group(1)
	return tag_name.lstrip("vV").strip() or "unknown"


def _parse_windows_asset(raw: dict[str, Any]) -> ReleaseAsset | None:
	name = str(raw.get("name") or "").strip()
	url = str(raw.get("browser_download_url") or "").strip()
	if not name or not url:
		return None
	lower = name.lower()
	if not lower.endswith(".zip"):
		return None
	if "windows" not in lower and not re.search(r"(?:^|[-_])win(?:32|64)?(?:[-_.]|$)", lower):
		return None
	if "src" in lower or "source" in lower:
		return None

	if "arm64" in lower or "aarch64" in lower:
		arch = "arm64"
	elif "x86-64" in lower or "x86_64" in lower or "amd64" in lower or "win64" in lower:
		arch = "x86_64"
	elif "x86" in lower or "win32" in lower or "i686" in lower:
		arch = "x86"
	else:
		return None

	has_isa_suffix = any(marker in lower for marker in _ISA_MARKERS)
	is_universal = "universal" in lower or not has_isa_suffix
	variant = name[:-4]  # strip .zip
	if "stockfish-" in variant.lower():
		variant = variant.split("stockfish-", 1)[1]
	score = 100 if is_universal else 50
	if "avx2" in lower:
		score = 60
	elif "sse41" in lower or "popcnt" in lower:
		score = 55

	size_raw = raw.get("size")
	size_bytes = int(size_raw) if isinstance(size_raw, int) and size_raw >= 0 else None
	digest = normalize_sha256_digest(
		raw.get("digest") if isinstance(raw.get("digest"), str) else None
	)
	return ReleaseAsset(
		name=name,
		download_url=url,
		size_bytes=size_bytes,
		sha256_digest=digest,
		platform="windows",
		architecture=arch,
		build_variant=variant,
		is_universal=is_universal,
		recommended_score=score,
	)


class StockfishProvider:
	"""Discovers and installs official Stockfish releases from GitHub."""

	def __init__(
		self,
		*,
		releases_url: str = STOCKFISH_RELEASES_API,
		allowed_hosts: tuple[str, ...] = STOCKFISH_ALLOWED_HOSTS,
	) -> None:
		self._releases_url = releases_url
		self._allowed_hosts = tuple(allowed_hosts)

	@property
	def provider_id(self) -> str:
		return "stockfish"

	@property
	def family_id(self) -> str:
		return "stockfish"

	@property
	def display_name(self) -> str:
		return "Stockfish"

	@property
	def description(self) -> str:
		return "Strong open-source UCI chess engine (official releases)"

	@property
	def license_name(self) -> str:
		return "GPL-3.0-only"

	@property
	def website_url(self) -> str:
		return STOCKFISH_DOWNLOAD_URL

	@property
	def source_url(self) -> str:
		return STOCKFISH_REPO_URL

	@property
	def allowed_hosts(self) -> tuple[str, ...]:
		return self._allowed_hosts

	@property
	def supports_version_selection(self) -> bool:
		return True

	async def list_releases(
		self,
		http_client: EngineHttpClient,
		*,
		include_prereleases: bool = False,
	) -> tuple[EngineRelease, ...]:
		payload = await http_client.fetch_json(
			self._releases_url,
			allowed_hosts=self._allowed_hosts,
		)
		items = [payload] if isinstance(payload, dict) else list(payload) if isinstance(payload, list) else []
		releases: list[EngineRelease] = []
		for item in items:
			if not isinstance(item, dict):
				continue
			is_draft = bool(item.get("draft", False))
			is_prerelease = bool(item.get("prerelease", False))
			if is_draft:
				continue
			if is_prerelease and not include_prereleases:
				continue
			tag_name = str(item.get("tag_name") or "").strip()
			if not tag_name:
				continue
			raw_name = str(item.get("name") or "").strip() or None
			version = _extract_version(tag_name, raw_name)
			display_name = raw_name or f"Stockfish {version}"
			raw_assets = item.get("assets")
			assets: list[ReleaseAsset] = []
			if isinstance(raw_assets, list):
				for raw_asset in raw_assets:
					if isinstance(raw_asset, dict):
						parsed = _parse_windows_asset(raw_asset)
						if parsed is not None:
							assets.append(parsed)
			releases.append(
				EngineRelease(
					provider_id=self.provider_id,
					version=version,
					release_tag=tag_name,
					display_name=display_name,
					published_at=str(item.get("published_at") or "").strip() or None,
					is_prerelease=is_prerelease,
					is_draft=is_draft,
					source_url=self.source_url,
					license_name=self.license_name,
					release_notes_url=str(item.get("html_url") or "").strip() or None,
					assets=tuple(assets),
				)
			)
		return tuple(releases)

	def compatible_assets(
		self,
		release: EngineRelease,
		host: HostHardwareInfo,
	) -> tuple[ReleaseAsset, ...]:
		return tuple(rank_compatible_assets(release.assets, host))

	def select_compatible_asset(
		self,
		release: EngineRelease,
		host: HostHardwareInfo,
	) -> ReleaseAsset | None:
		ranked = rank_compatible_assets(release.assets, host)
		return ranked[0] if ranked else None

	def explain_asset_selection(
		self,
		asset: ReleaseAsset | None,
		host: HostHardwareInfo,
	) -> str:
		return _explain_asset_selection(asset, host)

	def select_executable(self, extracted_files: tuple[Path, ...]) -> Path | None:
		exe_files = [path for path in extracted_files if path.suffix.lower() == ".exe"]
		if not exe_files:
			return None
		stockfish_exes = [path for path in exe_files if "stockfish" in path.name.lower()]
		candidates = stockfish_exes or exe_files
		candidates.sort(key=lambda p: (len(p.parts), p.name.lower()))
		return candidates[0]
