"""Username normalization shared by every social API adapter."""

from __future__ import annotations

__all__ = ["normalise_username", "username_key"]

_ALLOWED = "-_"


def normalise_username(value: str) -> str:
	"""Return a trimmed Lichess username or raise ``ValueError``.

	Lichess usernames are ASCII letters, digits, hyphens and underscores. The
	same rule protects URL paths and query parameters from injection.
	"""
	if not isinstance(value, str) or not value.strip():
		raise ValueError("A username is required")
	value = value.strip()
	if not all(character.isascii() and (character.isalnum() or character in _ALLOWED) for character in value):
		raise ValueError("Invalid Lichess username")
	return value


def username_key(value: str) -> str:
	"""Return the case-insensitive key Lichess uses for a username."""
	return normalise_username(value).lower()
