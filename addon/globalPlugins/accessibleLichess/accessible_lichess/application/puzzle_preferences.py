"""Small persisted preferences for continuing puzzle training."""

from __future__ import annotations

import json
from collections.abc import MutableMapping
from dataclasses import dataclass

_DIFFICULTIES = frozenset({"easiest", "easier", "normal", "harder", "hardest"})


@dataclass(frozen=True)
class PuzzleTrainingPreferences:
	theme: str = "mix"
	difficulty: str = "normal"
	recent_themes: tuple[str, ...] = ()
	auto_next: bool = False


def validate_puzzle_training_filter(theme: str, difficulty: str) -> tuple[str, str]:
	"""Validate and normalize the editable training filter before changing state."""
	valid_theme = PuzzleTrainingPreferencesStore._valid_theme(theme)
	if valid_theme is None:
		raise ValueError("Invalid puzzle theme")
	if not isinstance(difficulty, str) or difficulty not in _DIFFICULTIES:
		raise ValueError("Invalid puzzle difficulty")
	return valid_theme, difficulty


class PuzzleTrainingPreferencesStore:
	"""Persist only validated filters, never account data or puzzle results."""

	def __init__(self, storage: MutableMapping[str, object], *, recent_limit: int = 5):
		self._storage = storage
		self._recent_limit = max(1, recent_limit)

	def current(self) -> PuzzleTrainingPreferences:
		theme = self._valid_theme(self._storage.get("theme")) or "mix"
		difficulty = self._storage.get("difficulty")
		if not isinstance(difficulty, str) or difficulty not in _DIFFICULTIES:
			difficulty = "normal"
		recent_themes = self._read_recent()
		return PuzzleTrainingPreferences(theme, difficulty, recent_themes, self._storage.get("autoNext") is True)

	@property
	def offline_database_path(self) -> str | None:
		value = self._storage.get("offlineDatabasePath")
		return value.strip() if isinstance(value, str) and value.strip() and len(value) <= 4096 else None

	def set_offline_database_path(self, path: str) -> None:
		value = path.strip()
		if not value or len(value) > 4096 or "\0" in value:
			raise ValueError("Offline puzzle database path is invalid")
		self._storage["offlineDatabasePath"] = value

	def record_selection(self, theme: str, difficulty: str) -> PuzzleTrainingPreferences:
		valid_theme, difficulty = validate_puzzle_training_filter(theme, difficulty)
		recent = tuple(item for item in self._read_recent() if item != valid_theme)
		recent = (valid_theme, *recent[: self._recent_limit - 1])
		self._storage["theme"] = valid_theme
		self._storage["difficulty"] = difficulty
		self._storage["recentThemes"] = json.dumps(recent, separators=(",", ":"))
		return PuzzleTrainingPreferences(valid_theme, difficulty, recent, self.current().auto_next)

	def set_auto_next(self, enabled: bool) -> None:
		if not isinstance(enabled, bool):
			raise TypeError("Automatic next-puzzle preference must be boolean")
		self._storage["autoNext"] = enabled

	def _read_recent(self) -> tuple[str, ...]:
		value = self._storage.get("recentThemes", "")
		if not isinstance(value, str) or not value or len(value) > 4096:
			return ()
		try:
			items = json.loads(value)
		except (json.JSONDecodeError, TypeError, RecursionError):
			return ()
		if not isinstance(items, list):
			return ()
		return tuple(dict.fromkeys(
			theme for item in items if (theme := self._valid_theme(item)) is not None
		))[: self._recent_limit]

	@staticmethod
	def _valid_theme(value: object) -> str | None:
		if not isinstance(value, str):
			return None
		theme = value.strip()
		if not 1 <= len(theme) <= 64:
			return None
		if any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for character in theme):
			return None
		return theme
