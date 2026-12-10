"""Provider protocol for downloadable chess engines."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from ..download import EngineHttpClient
from ..models import EngineRelease, HostHardwareInfo, ReleaseAsset


class EngineProvider(Protocol):
	"""Contract for discovering and selecting downloadable engine releases."""

	@property
	def provider_id(self) -> str: ...

	@property
	def family_id(self) -> str: ...

	@property
	def display_name(self) -> str: ...

	@property
	def description(self) -> str: ...

	@property
	def license_name(self) -> str: ...

	@property
	def website_url(self) -> str: ...

	@property
	def source_url(self) -> str: ...

	@property
	def allowed_hosts(self) -> tuple[str, ...]: ...

	@property
	def supports_version_selection(self) -> bool: ...

	async def list_releases(
		self,
		http_client: EngineHttpClient,
		*,
		include_prereleases: bool = False,
	) -> tuple[EngineRelease, ...]: ...

	def select_compatible_asset(
		self,
		release: EngineRelease,
		host: HostHardwareInfo,
	) -> ReleaseAsset | None: ...

	def compatible_assets(
		self,
		release: EngineRelease,
		host: HostHardwareInfo,
	) -> tuple[ReleaseAsset, ...]: ...

	def explain_asset_selection(
		self,
		asset: ReleaseAsset | None,
		host: HostHardwareInfo,
	) -> str: ...

	def select_executable(self, extracted_files: tuple[Path, ...]) -> Path | None: ...
