"""Per-engine resource presets, UCI option validation and defaults."""

from __future__ import annotations

import os
from dataclasses import replace

from .configuration import EngineConfigurationError
from .models import (
	EngineCapabilities,
	EngineOptionKind,
	EngineOptionSpec,
	EnginePreset,
	EngineProfile,
)


def _clamp_spec(value: int, spec: EngineOptionSpec | None, *, fallback_min: int, fallback_max: int) -> int:
	lo = spec.minimum if spec is not None and spec.minimum is not None else fallback_min
	hi = spec.maximum if spec is not None and spec.maximum is not None else fallback_max
	if lo > hi:
		lo, hi = hi, lo
	return max(lo, min(hi, value))


def recommended_resources(
	preset: EnginePreset,
	capabilities: EngineCapabilities | None = None,
	*,
	cpu_count: int | None = None,
) -> tuple[int, int]:
	"""Return conservative ``(threads, hash_mb)`` for an NVDA-hosted chess engine."""
	cpus = max(1, cpu_count if cpu_count is not None else (os.cpu_count() or 2))
	if preset is EnginePreset.LIGHTWEIGHT:
		threads, hash_mb = 1, 32
	elif preset is EnginePreset.PERFORMANCE:
		threads = min(4, max(1, cpus // 2))
		hash_mb = 256
	else:
		# Balanced (and Custom baseline)
		threads = min(2, cpus)
		hash_mb = 64

	if capabilities is not None:
		threads = _clamp_spec(
			threads,
			capabilities.option_spec("Threads"),
			fallback_min=1,
			fallback_max=128,
		)
		hash_mb = _clamp_spec(
			hash_mb,
			capabilities.option_spec("Hash"),
			fallback_min=1,
			fallback_max=65536,
		)
	return threads, hash_mb


def apply_preset_to_profile(
	profile: EngineProfile,
	preset: EnginePreset,
	capabilities: EngineCapabilities | None = None,
	*,
	cpu_count: int | None = None,
) -> EngineProfile:
	"""Apply a resource preset while respecting advertised engine limits."""
	if preset is EnginePreset.CUSTOM:
		return replace(profile, preset=EnginePreset.CUSTOM)
	threads, hash_mb = recommended_resources(preset, capabilities, cpu_count=cpu_count)
	return replace(profile, threads=threads, hash_mb=hash_mb, preset=preset)


def reset_profile_to_recommended(
	installation_id: str,
	capabilities: EngineCapabilities | None = None,
	*,
	cpu_count: int | None = None,
) -> EngineProfile:
	"""Return a fresh Balanced profile with no custom UCI overrides."""
	threads, hash_mb = recommended_resources(
		EnginePreset.BALANCED,
		capabilities,
		cpu_count=cpu_count,
	)
	return EngineProfile(
		installation_id=installation_id,
		threads=threads,
		hash_mb=hash_mb,
		preset=EnginePreset.BALANCED,
		uci_options=(),
	)


def reset_profile_to_engine_defaults(
	installation_id: str,
	capabilities: EngineCapabilities | None = None,
) -> EngineProfile:
	"""Return a profile using the engine's own advertised defaults for Threads/Hash."""
	threads = 1
	hash_mb = 64
	if capabilities is not None:
		t_spec = capabilities.option_spec("Threads")
		if t_spec is not None and isinstance(t_spec.default, int) and not isinstance(t_spec.default, bool):
			threads = max(1, min(128, t_spec.default))
		h_spec = capabilities.option_spec("Hash")
		if h_spec is not None and isinstance(h_spec.default, int) and not isinstance(h_spec.default, bool):
			hash_mb = max(1, min(65536, h_spec.default))
	return EngineProfile(
		installation_id=installation_id,
		threads=threads,
		hash_mb=hash_mb,
		preset=EnginePreset.CUSTOM if (threads != 1 or hash_mb != 64) else EnginePreset.BALANCED,
		uci_options=(),
	)


def validate_uci_option_value(spec: EngineOptionSpec, value: object) -> str | int | bool:
	"""Validate one user-provided value against an advertised UCI option spec."""
	if spec.kind is EngineOptionKind.CHECK:
		if not isinstance(value, bool):
			raise EngineConfigurationError(f"{spec.name} must be a boolean")
		return value
	if spec.kind is EngineOptionKind.SPIN:
		if isinstance(value, bool) or not isinstance(value, int):
			raise EngineConfigurationError(f"{spec.name} must be an integer")
		if spec.minimum is not None and value < spec.minimum:
			raise EngineConfigurationError(f"{spec.name} must be at least {spec.minimum}")
		if spec.maximum is not None and value > spec.maximum:
			raise EngineConfigurationError(f"{spec.name} must be no more than {spec.maximum}")
		return value
	if spec.kind is EngineOptionKind.COMBO:
		text = str(value)
		if spec.choices and text not in spec.choices:
			raise EngineConfigurationError(
				f"{spec.name} must be one of: {', '.join(spec.choices)}"
			)
		return text
	if spec.kind is EngineOptionKind.STRING:
		return str(value)
	raise EngineConfigurationError(f"{spec.name} is an action button and has no stored value")
