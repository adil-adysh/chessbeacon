"""Accessible presentation helpers for the Chess Engines manager."""

from __future__ import annotations

from dataclasses import dataclass

from ..engine.models import (
	EngineHealth,
	EngineInstallation,
	EngineRelease,
	HostHardwareInfo,
	ReleaseAsset,
)


@dataclass(frozen=True)
class EngineSelectionActions:
	"""Enabled/disabled state of manager controls for the current selection."""

	can_configure: bool
	can_set_default_analysis: bool
	can_set_default_opponent: bool
	can_test: bool
	can_check_updates: bool
	can_update: bool
	can_remove: bool
	can_info: bool
	can_download: bool
	can_add_existing: bool
	can_cancel_operation: bool


def format_size_mb(size_bytes: int | None) -> str:
	if size_bytes is None or size_bytes <= 0:
		return "unknown size"
	mb = size_bytes / (1024 * 1024)
	if mb >= 10:
		return f"{round(mb)} megabytes"
	return f"{mb:.1f} megabytes"


def format_installed_engine_item(
	installation: EngineInstallation,
	*,
	default_analysis_id: str | None,
	default_opponent_id: str | None,
) -> str:
	parts: list[str] = [installation.display_name]
	if installation.managed:
		parts.append("installed")
	else:
		parts.append("manually registered")

	if installation.health is EngineHealth.MISSING_EXECUTABLE:
		parts.append("executable unavailable")
	elif installation.health is EngineHealth.VALIDATION_FAILED:
		parts.append("validation failed")
	elif installation.health is EngineHealth.VALIDATION_PENDING:
		parts.append("validation pending")
	elif installation.health is EngineHealth.INCOMPATIBLE:
		parts.append("incompatible")

	is_analysis = installation.installation_id == default_analysis_id
	is_opponent = installation.installation_id == default_opponent_id
	if is_analysis and is_opponent:
		parts.append("default analysis and opponent engine")
	elif is_analysis:
		parts.append("default analysis engine")
	elif is_opponent:
		parts.append("default opponent engine")
	return ", ".join(parts) + "."


def format_release_announcement(
	release: EngineRelease,
	asset: ReleaseAsset | None,
) -> str:
	if asset is None:
		return f"{release.display_name}. No compatible Windows build found."
	return f"{release.display_name} is available. Download size, {format_size_mb(asset.size_bytes)}."


def format_release_details(
	release: EngineRelease,
	asset: ReleaseAsset | None,
	*,
	install_dir: str,
	already_installed: bool,
	explanation: str,
) -> str:
	lines = [
		f"Engine: {release.display_name}",
		f"Version: {release.version}",
		f"Licence: {release.license_name or 'See upstream repository'}",
		f"Already installed: {'Yes' if already_installed else 'No'}",
	]
	if asset is not None:
		lines.extend([
			f"Recommended build: {asset.build_variant} ({asset.architecture})",
			f"Download size: {format_size_mb(asset.size_bytes)}",
		])
	else:
		lines.append("Recommended build: None compatible")
	lines.append(f"Installation location: {install_dir}")
	lines.append(explanation)
	return "\n".join(lines)


def format_engine_info(
	installation: EngineInstallation,
	*,
	is_default_analysis: bool,
	is_default_opponent: bool,
) -> str:
	lines = [
		f"Name: {installation.display_name}",
		f"Type: {'Managed download' if installation.managed else 'Manually registered external engine'}",
		f"Version: {installation.version or 'Unknown'}",
		f"UCI identity: {installation.uci_name or 'Not probed'}",
		f"Author: {installation.uci_author or 'Unknown'}",
		f"Architecture: {installation.platform} {installation.architecture}",
		f"Health: {installation.health.value.replace('_', ' ')}",
		f"Executable path: {installation.executable_path}",
		f"Default for analysis: {'Yes' if is_default_analysis else 'No'}",
		f"Default for opponent: {'Yes' if is_default_opponent else 'No'}",
	]
	if installation.license_name:
		lines.append(f"Licence: {installation.license_name}")
	if installation.source_url:
		lines.append(f"Source code: {installation.source_url}")
	if installation.download_url:
		lines.append(f"Download URL: {installation.download_url}")
	if installation.artifact_digest:
		lines.append(f"Archive SHA-256: {installation.artifact_digest}")
	if installation.executable_fingerprint:
		lines.append(f"Executable SHA-256: {installation.executable_fingerprint}")
	return "\n".join(lines)


def available_actions_for_selection(
	installation: EngineInstallation | None,
	*,
	operation_active: bool,
	default_analysis_id: str | None,
	default_opponent_id: str | None,
	update_available: bool = False,
) -> EngineSelectionActions:
	has_sel = installation is not None
	is_usable = (
		installation is not None
		and installation.health not in {EngineHealth.MISSING_EXECUTABLE, EngineHealth.INCOMPATIBLE}
	)
	is_managed = bool(installation is not None and installation.managed)
	return EngineSelectionActions(
		can_configure=has_sel and not operation_active,
		can_set_default_analysis=is_usable and installation.installation_id != default_analysis_id,
		can_set_default_opponent=is_usable and installation.installation_id != default_opponent_id,
		can_test=has_sel and not operation_active,
		can_check_updates=is_managed and not operation_active,
		can_update=is_managed and update_available and not operation_active,
		can_remove=has_sel and not operation_active,
		can_info=has_sel,
		can_download=not operation_active,
		can_add_existing=not operation_active,
		can_cancel_operation=operation_active,
	)


def format_host_summary(host: HostHardwareInfo) -> str:
	emu = " (emulated process)" if host.is_emulated else ""
	return f"{host.os_name} {host.native_arch}{emu}"
