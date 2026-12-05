from dataclasses import replace
from pathlib import Path
from typing import Protocol

from .models import EngineOptions


class EngineConfigurationError(ValueError):
	"""Raised when an engine executable or preference is invalid."""


class ConfigSection(Protocol):
	def __setitem__(self, key: str, value: object) -> None: ...


def validate_engine_options(options: EngineOptions) -> EngineOptions:
	if options.path is not None:
		if not options.path.strip():
			raise EngineConfigurationError("Engine executable path cannot be empty")
		path = Path(options.path).expanduser()
		if not path.exists():
			raise EngineConfigurationError(f"Engine executable does not exist: {options.path}")
		if not path.is_file():
			raise EngineConfigurationError("Engine executable path must point to a file")
		path_value = str(path.resolve())
	else:
		path_value = None

	if not _is_int_in_range(options.threads, 1, 128):
		raise EngineConfigurationError("Threads must be an integer from 1 to 128")
	if not _is_int_in_range(options.hash_mb, 1, 65536):
		raise EngineConfigurationError("Hash memory must be an integer from 1 to 65536 MB")
	if not _is_int_in_range(options.multipv, 1, 128):
		raise EngineConfigurationError("MultiPV must be an integer from 1 to 128")
	if isinstance(options.time_limit, bool) or not isinstance(options.time_limit, (int, float)) or not 0 < options.time_limit <= 600:
		raise EngineConfigurationError("Analysis time must be greater than 0 and no more than 600 seconds")
	if options.depth_limit is not None and not _is_int_in_range(options.depth_limit, 1, 256):
		raise EngineConfigurationError("Analysis depth must be an integer from 1 to 256")
	if options.node_limit is not None and not _is_int_in_range(options.node_limit, 1, 100_000_000):
		raise EngineConfigurationError("Analysis node limit must be an integer from 1 to 100 million")
	if not _is_int_in_range(options.pv_length, 1, 256):
		raise EngineConfigurationError("Principal variation length must be an integer from 1 to 256")
	if options.verbosity not in {"minimal", "standard", "detailed"}:
		raise EngineConfigurationError("Speech verbosity must be minimal, standard, or detailed")
	return replace(options, path=path_value)


def serialize_engine_options(options: EngineOptions) -> dict[str, int | str | bool]:
	"""Convert engine preferences to values accepted by NVDA's config spec."""
	return {
		"path": options.path or "",
		"threads": options.threads,
		"hashMb": options.hash_mb,
		"multipv": options.multipv,
		"timeLimit": int(options.time_limit),
		"depthLimit": options.depth_limit or 0,
		"nodeLimit": options.node_limit or 0,
		"pvLength": options.pv_length,
		"verbosity": options.verbosity,
		"prefetch": options.prefetch,
	}


def save_engine_options(settings: ConfigSection, options: EngineOptions) -> None:
	"""Assign serialized preferences through NVDA's item-assignment config API."""
	for key, value in serialize_engine_options(options).items():
		settings[key] = value


def _is_int_in_range(value: object, minimum: int, maximum: int) -> bool:
	return isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= maximum
