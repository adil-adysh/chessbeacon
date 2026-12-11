from dataclasses import replace
from pathlib import Path
from typing import Protocol

from ..speech_levels import verbosity_from_setting
from .models import EngineAnnouncementMode, EngineAnnouncementPolicy, EngineAnnouncementTrigger, EngineOptions

TIME_LIMIT_MIN_SECONDS = 1
TIME_LIMIT_MAX_SECONDS = 600


class EngineConfigurationError(ValueError):
	"""Raised when an engine executable or preference is invalid."""


class ConfigSection(Protocol):
	def __getitem__(self, key: str) -> object: ...
	def __setitem__(self, key: str, value: object) -> None: ...


def load_engine_options(settings: ConfigSection) -> EngineOptions:
	"""Build an immutable preference snapshot from NVDA's configuration map."""
	stored_verbosity = str(settings["verbosity"])
	return EngineOptions(
		path=(settings["path"] or None),
		threads=int(settings["threads"]),
		hash_mb=int(settings["hashMb"]),
		multipv=int(settings["multipv"]),
		time_limit=float(settings["timeLimit"]),
		depth_limit=int(settings["depthLimit"]) or None,
		node_limit=int(settings["nodeLimit"]) or None,
		pv_length=int(settings["pvLength"]),
		verbosity=verbosity_from_setting(stored_verbosity).value,
		prefetch=bool(settings["prefetch"]),
	)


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
	if isinstance(options.time_limit, bool) or not isinstance(options.time_limit, (int, float)):
		raise EngineConfigurationError("Analysis time must be a number of seconds")
	time_limit = _whole_seconds(options.time_limit)
	if time_limit < TIME_LIMIT_MIN_SECONDS:
		raise EngineConfigurationError(
			f"Analysis time must be at least {TIME_LIMIT_MIN_SECONDS} second"
		)
	if time_limit > TIME_LIMIT_MAX_SECONDS:
		raise EngineConfigurationError(
			f"Analysis time must be no more than {TIME_LIMIT_MAX_SECONDS} seconds"
		)
	if options.depth_limit is not None and not _is_int_in_range(options.depth_limit, 1, 256):
		raise EngineConfigurationError("Analysis depth must be an integer from 1 to 256")
	if options.node_limit is not None and not _is_int_in_range(options.node_limit, 1, 100_000_000):
		raise EngineConfigurationError("Analysis node limit must be an integer from 1 to 100 million")
	if not _is_int_in_range(options.pv_length, 1, 256):
		raise EngineConfigurationError("Principal variation length must be an integer from 1 to 256")
	try:
		verbosity = verbosity_from_setting(options.verbosity).value
	except ValueError as error:
		raise EngineConfigurationError("Speech verbosity must be beginner, intermediate, or advanced") from error
	return replace(options, path=path_value, time_limit=float(time_limit), verbosity=verbosity)


def serialize_engine_options(options: EngineOptions) -> dict[str, int | str | bool]:
	"""Convert engine preferences to values accepted by NVDA's config spec.

	The configuration model stores analysis time as whole seconds, matching the integer
	NVDA specification and the settings dialog, so a saved value always reloads unchanged.
	"""
	return {
		"path": options.path or "",
		"threads": options.threads,
		"hashMb": options.hash_mb,
		"multipv": options.multipv,
		"timeLimit": _whole_seconds(options.time_limit),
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


def load_engine_announcement_policy(settings: ConfigSection) -> EngineAnnouncementPolicy:
	"""Read the saved automatic-speech policy, tolerating older configurations.

	A missing or unknown value falls back to the default rather than failing the
	whole settings load, so an add-on upgrade never loses the engine settings.
	"""
	mode = _section_choice(settings, "announceMode", {member.value for member in EngineAnnouncementMode})
	trigger = _section_choice(
		settings, "announceTrigger", {member.value for member in EngineAnnouncementTrigger}
	)
	return EngineAnnouncementPolicy(
		mode=mode or EngineAnnouncementMode.LINE,
		trigger=trigger or EngineAnnouncementTrigger.EVERY_RESULT,
	)


def serialize_engine_announcement_policy(
	policy: EngineAnnouncementPolicy,
) -> dict[str, str]:
	return {
		"announceMode": EngineAnnouncementMode(policy.mode).value,
		"announceTrigger": EngineAnnouncementTrigger(policy.trigger).value,
	}


def save_engine_announcement_policy(
	settings: ConfigSection, policy: EngineAnnouncementPolicy
) -> None:
	for key, value in serialize_engine_announcement_policy(policy).items():
		settings[key] = value


def _section_choice(settings: ConfigSection, key: str, allowed: set[str]) -> str | None:
	try:
		value = settings[key]
	except (KeyError, TypeError):
		return None
	text = str(value)
	return text if text in allowed else None


def _whole_seconds(value: float) -> int:
	"""Round a duration to the whole seconds the configuration model stores."""
	return int(value + 0.5)


def _is_int_in_range(value: object, minimum: int, maximum: int) -> bool:
	return isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= maximum
