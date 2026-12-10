"""Host hardware detection and conservative compatible asset selection."""

from __future__ import annotations

import os
import platform
import struct
import sys

from .models import HostHardwareInfo, ReleaseAsset


def _normalize_arch(raw: str | None) -> str:
	value = (raw or "").strip().lower()
	if value in {"amd64", "x86_64", "x64"}:
		return "x86_64"
	if value in {"arm64", "aarch64"}:
		return "arm64"
	if value in {"x86", "i386", "i686"}:
		return "x86"
	return value or "unknown"


def detect_host_hardware() -> HostHardwareInfo:
	"""Detect host OS, native architecture, process architecture and emulation."""
	os_name = "windows" if sys.platform.startswith("win") else sys.platform
	machine = _normalize_arch(platform.machine())
	proc_arch = _normalize_arch(os.environ.get("PROCESSOR_ARCHITECTURE"))
	wow64_arch = _normalize_arch(os.environ.get("PROCESSOR_ARCHITEW6432"))

	pointer_bits = struct.calcsize("P") * 8
	process_arch = machine if machine != "unknown" else ("x86_64" if pointer_bits == 64 else "x86")
	if os_name == "windows" and proc_arch != "unknown":
		process_arch = proc_arch

	if os_name == "windows" and wow64_arch != "unknown":
		native_arch = wow64_arch
		is_emulated = native_arch != process_arch
	else:
		native_arch = process_arch
		is_emulated = False

	# Deliberately do not infer SIMD/ISA extensions from processor marketing strings.
	return HostHardwareInfo(
		os_name=os_name,
		native_arch=native_arch,
		process_arch=process_arch,
		is_emulated=is_emulated,
		cpu_features=frozenset(),
	)


def is_asset_compatible(asset: ReleaseAsset, host: HostHardwareInfo) -> bool:
	"""Return whether an asset can run on the detected host."""
	if asset.platform != host.os_name:
		return False
	if asset.architecture == host.native_arch:
		return True
	# Windows on ARM64 can run x86_64/x86 builds under OS emulation if no native ARM64 build exists.
	if host.os_name == "windows" and host.native_arch == "arm64" and asset.architecture in {"x86_64", "x86"}:
		return True
	# x86_64 Windows can run x86 builds.
	return bool(host.os_name == "windows" and host.native_arch == "x86_64" and asset.architecture == "x86")


def rank_compatible_assets(
	assets: tuple[ReleaseAsset, ...] | list[ReleaseAsset],
	host: HostHardwareInfo,
) -> list[ReleaseAsset]:
	"""Return compatible assets ordered from safest/most recommended to fallback."""
	compatible = [asset for asset in assets if is_asset_compatible(asset, host)]

	def sort_key(asset: ReleaseAsset) -> tuple[int, int, int, str]:
		native_match = 1 if asset.architecture == host.native_arch else 0
		universal_match = 1 if asset.is_universal else 0
		return (native_match, universal_match, asset.recommended_score, asset.name)

	return sorted(compatible, key=sort_key, reverse=True)


def explain_asset_selection(
	selected: ReleaseAsset | None,
	host: HostHardwareInfo,
) -> str:
	"""Explain why an asset was recommended or why compatibility is limited."""
	if selected is None:
		return (
			f"No compatible {host.os_name} ({host.native_arch}) build was found in this release. "
			"You can still add an existing UCI engine manually."
		)
	if selected.architecture != host.native_arch:
		return (
			f"Selected {selected.build_variant} ({selected.architecture}) as a conservative fallback "
			f"for {host.native_arch}. Advanced users can choose another build if needed."
		)
	if selected.is_universal:
		return (
			f"Selected the official universal {selected.architecture} build so it works reliably "
			"without assuming specific CPU instruction-set extensions."
		)
	return (
		f"Selected {selected.build_variant} for {host.native_arch}. "
		"CPU instruction-set extensions are not inferred from the processor name."
	)
