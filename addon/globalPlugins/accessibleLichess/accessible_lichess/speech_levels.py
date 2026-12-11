"""Shared chess speech levels and saved-value compatibility."""

from __future__ import annotations

from enum import Enum


class Verbosity(str, Enum):
	BEGINNER = "beginner"
	INTERMEDIATE = "intermediate"
	ADVANCED = "advanced"
	# Keep source compatibility for existing formatter callers.
	DETAILED = BEGINNER
	STANDARD = INTERMEDIATE
	MINIMAL = ADVANCED


def verbosity_from_setting(value: str | Verbosity) -> Verbosity:
	"""Resolve current and legacy saved labels to the three shared speech levels."""
	legacy = {
		"detailed": Verbosity.BEGINNER,
		"standard": Verbosity.INTERMEDIATE,
		"minimal": Verbosity.ADVANCED,
	}
	if isinstance(value, Verbosity):
		return value
	text = str(value)
	return legacy[text] if text in legacy else Verbosity(text)
