from __future__ import annotations

import json
import threading
from dataclasses import replace
from itertools import islice
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from ..lichess.client import AuthenticatedLichessClient, LichessClient
from .models import Puzzle, PuzzleSource
from .reconstruction import puzzle_from_payload


class PuzzleApi:
	"""Thin adapter for documented Lichess puzzle endpoints.

	Call methods from a worker. Anonymous methods use the public client; private
	training, history and result methods require the corresponding OAuth scope.
	"""

	def __init__(self, public: LichessClient, authenticated: AuthenticatedLichessClient | None = None):
		self._public = public
		self._authenticated = authenticated

	def daily(self) -> Puzzle:
		return puzzle_from_payload(self._public.get_json("/api/puzzle/daily"), source=PuzzleSource.DAILY)

	def by_id(self, puzzle_id: str) -> Puzzle:
		puzzle_id = _puzzle_id(puzzle_id)
		if not puzzle_id:
			raise ValueError("Invalid puzzle ID")
		return puzzle_from_payload(
			self._public.get_json(f"/api/puzzle/{quote(puzzle_id, safe='')}"), source=PuzzleSource.ID
		)

	def next(self, *, angle: str = "mix", difficulty: str | None = None, color: str | None = None) -> Puzzle:
		angle = _validate_angle(angle)
		query = {"angle": angle}
		if difficulty is not None:
			if difficulty not in {"easiest", "easier", "normal", "harder", "hardest"}:
				raise ValueError("Unsupported puzzle difficulty")
			query["difficulty"] = difficulty
		if color is not None:
			if color not in {"white", "black"}:
				raise ValueError("Color must be white or black")
			query["color"] = color
		payload = self._private().get_json(f"/api/puzzle/next?{urlencode(query)}")
		return replace(puzzle_from_payload(payload, source=PuzzleSource.TRAINING), angle=angle)

	def batch(self, *, angle: str = "mix", count: int = 5, difficulty: str | None = None) -> tuple[Puzzle, ...]:
		if not 1 <= count <= 50:
			raise ValueError("Puzzle batch size must be from 1 to 50")
		angle = _validate_angle(angle)
		query = {"nb": str(count)}
		if difficulty is not None:
			if difficulty not in {"easiest", "easier", "normal", "harder", "hardest"}:
				raise ValueError("Unsupported puzzle difficulty")
			query["difficulty"] = difficulty
		payload = self._private().get_json(f"/api/puzzle/batch/{quote(_validate_angle(angle), safe='')}?{urlencode(query)}")
		if not isinstance(payload, dict) or not isinstance(payload.get("puzzles"), list):
			raise ValueError("Lichess returned an invalid puzzle batch")  # noqa: TRY004
		return tuple(replace(puzzle_from_payload(item), angle=angle) for item in payload["puzzles"])

	def submit(self, *, angle: str, puzzle_id: str, won: bool, rated: bool) -> dict[str, Any]:
		payload = {"solutions": [{"id": puzzle_id, "win": won, "rated": rated}]}
		response = self._private().post_text(
			f"/api/puzzle/batch/{quote(_validate_angle(angle), safe='')}",
			json.dumps(payload, separators=(",", ":")),
			"application/json",
		)
		try:
			data = json.loads(response.decode("utf-8"))
		except (UnicodeDecodeError, json.JSONDecodeError) as error:
			raise ValueError("Lichess returned an invalid puzzle result") from error
		if not isinstance(data, dict):
			raise ValueError("Lichess returned an invalid puzzle result")  # noqa: TRY004
		return data

	def replay_ids(self, days: int = 30, theme: str = "mix") -> tuple[str, ...]:
		if not isinstance(days, int) or isinstance(days, bool) or days < 1:
			raise ValueError("Replay days must be a positive integer")
		data = self._private().get_json(f"/api/puzzle/replay/{days}/{quote(_validate_angle(theme), safe='')}")
		replay = data.get("replay") if isinstance(data, dict) else None
		if not isinstance(replay, dict) or not isinstance(replay.get("remaining"), list):
			raise ValueError("Lichess returned invalid replay data")  # noqa: TRY004
		remaining = replay["remaining"]
		if any(not isinstance(item, str) or not item for item in remaining):
			raise ValueError("Lichess returned invalid replay puzzle IDs")
		return tuple(remaining)

	def dashboard(self, days: int = 30) -> dict[str, Any]:
		if not isinstance(days, int) or isinstance(days, bool) or days < 1:
			raise ValueError("Dashboard days must be a positive integer")
		data = self._private().get_json(f"/api/puzzle/dashboard/{days}")
		if not isinstance(data, dict):
			raise ValueError("Lichess returned invalid dashboard data")  # noqa: TRY004
		return data

	def storm_dashboard(self, username: str, days: int = 30) -> dict[str, Any]:
		if (
			not isinstance(username, str)
			or not 2 <= len(username.strip()) <= 30
			or any(character.isspace() or ord(character) < 32 for character in username.strip())
			or not isinstance(days, int)
			or isinstance(days, bool)
			or not 0 <= days <= 365
		):
			raise ValueError("Invalid username or Puzzle Storm history range")
		data = self._public.get_json(
			f"/api/storm/dashboard/{quote(username.strip(), safe='')}?{urlencode({'days': days})}"
		)
		if not isinstance(data, dict):
			raise ValueError("Lichess returned invalid Puzzle Storm dashboard data")  # noqa: TRY004
		return data

	def race_results(self, race_id: str) -> dict[str, Any]:
		if not race_id or "/" in race_id:
			raise ValueError("Invalid puzzle race ID")
		data = self._private().get_json(f"/api/racer/{quote(race_id, safe='')}")
		if not isinstance(data, dict):
			raise ValueError("Lichess returned invalid puzzle race data")  # noqa: TRY004
		return data

	def activity(
		self,
		*,
		maximum: int = 100,
		before: int | None = None,
		since: int | None = None,
	) -> tuple[dict[str, Any], ...]:
		if not isinstance(maximum, int) or isinstance(maximum, bool) or maximum < 1:
			raise ValueError("Puzzle activity limit must be a positive integer")
		if before is not None and (not isinstance(before, int) or isinstance(before, bool) or before < 1_356_998_400_070):
			raise ValueError("Puzzle activity cursor must be a valid timestamp")
		if since is not None and (not isinstance(since, int) or isinstance(since, bool) or since < 1_356_998_400_070):
			raise ValueError("Puzzle activity start must be a valid timestamp")
		cancel = threading.Event()
		query = {"max": str(maximum)}
		if before is not None:
			query["before"] = str(before)
		if since is not None:
			query["since"] = str(since)
		path = f"/api/puzzle/activity?{urlencode(query)}"
		return tuple(islice(self._private().iter_ndjson(path, cancel), maximum))

	def racer_create(self) -> dict[str, Any]:
		data = self._private().post("/api/racer")
		try:
			parsed = json.loads(data.decode("utf-8"))
		except (UnicodeDecodeError, json.JSONDecodeError) as error:
			raise ValueError("Lichess returned invalid puzzle race data") from error
		if not isinstance(parsed, dict):
			raise ValueError("Lichess returned invalid puzzle race data")  # noqa: TRY004
		tracer_id = parsed.get("id")
		tracer_url = parsed.get("url")
		url = urlsplit(tracer_url) if isinstance(tracer_url, str) else None
		if (
			not isinstance(tracer_id, str)
			or not tracer_id
			or url is None
			or url.scheme != "https"
			or url.hostname not in {"lichess.org", "www.lichess.org"}
			or not url.path.startswith("/racer")
		):
			raise ValueError("Lichess returned invalid puzzle race data")
		return parsed

	def _private(self) -> AuthenticatedLichessClient:
		if self._authenticated is None:
			raise PermissionError("Sign in to Lichess to use this puzzle feature")
		return self._authenticated


def _validate_angle(angle: str) -> str:
	value = angle.strip()
	if not value or len(value) > 64 or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for char in value):
		raise ValueError("Invalid Lichess puzzle theme")
	return value


def _puzzle_id(value: str) -> str:
	text = value.strip()
	if text.startswith(("https://", "http://")):
		parsed = urlsplit(text)
		if parsed.hostname not in {"lichess.org", "www.lichess.org"}:
			return ""
		parts = [part for part in parsed.path.split("/") if part]
		if len(parts) >= 2 and parts[0] == "training":
			return parts[1]
		return ""
	return "" if "/" in text else text
