from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode


_REALTIME_LIMITS = {0, 15, 30, 45, 60, 90}
_DECLINE_REASONS = {
	"generic",
	"later",
	"tooFast",
	"tooSlow",
	"timeControl",
	"rated",
	"casual",
	"standard",
	"variant",
	"noBot",
	"onlyBot",
}


@dataclass(frozen=True)
class ChallengeSummary:
	id: str
	opponent: str
	status: str
	rated: bool


@dataclass(frozen=True)
class ChallengeLists:
	incoming: tuple[ChallengeSummary, ...]
	outgoing: tuple[ChallengeSummary, ...]


class LichessChallenges:
	"""Board API challenge operations. Call from a worker, not NVDA UI callbacks."""

	def __init__(self, api):
		self._api = api

	def list_challenges(self) -> ChallengeLists:
		data: Any = self._api.get_json("/api/challenge")
		if not isinstance(data, dict):
			raise ValueError("Lichess challenge list response must be an object")
		return ChallengeLists(
			self._parse_list(data.get("in"), "challenger"),
			self._parse_list(data.get("out"), "destUser"),
		)

	def create(
		self,
		username: str,
		*,
		rated: bool,
		initial_seconds: int,
		increment_seconds: int,
		color: str = "random",
	):
		if not username or not username.strip():
			raise ValueError("username must not be empty")
		if not isinstance(rated, bool):
			raise ValueError("rated must be a boolean")
		if not self._valid_initial_time(initial_seconds):
			raise ValueError("unsupported real-time time control")
		if not isinstance(increment_seconds, int) or isinstance(increment_seconds, bool) or not 0 <= increment_seconds <= 60:
			raise ValueError("increment must be an integer from 0 to 60 seconds")
		if color not in {"white", "black", "random"}:
			raise ValueError("color must be white, black, or random")
		path = f"/api/challenge/{quote(username.strip(), safe='')}"
		return self._api.open_stream(
			path,
			method="POST",
			form={
				"rated": str(rated).lower(),
				"clock.limit": str(initial_seconds),
				"clock.increment": str(increment_seconds),
				"color": color,
				"variant": "standard",
				"keepAliveStream": "true",
			},
		)

	def accept(self, challenge_id: str, color: str | None = None) -> None:
		path = self._challenge_path(challenge_id, "accept")
		if color is not None:
			if color not in {"white", "black"}:
				raise ValueError("color must be white or black")
			path += "?" + urlencode({"color": color})
		self._api.post(path)

	def decline(self, challenge_id: str, *, reason: str = "generic") -> None:
		if reason not in _DECLINE_REASONS:
			raise ValueError("unsupported challenge decline reason")
		self._api.post_form(self._challenge_path(challenge_id, "decline"), {"reason": reason})

	def cancel(self, challenge_id: str) -> None:
		self._api.post(self._challenge_path(challenge_id, "cancel"))

	@staticmethod
	def _valid_initial_time(seconds: int) -> bool:
		return (
			isinstance(seconds, int)
			and not isinstance(seconds, bool)
			and seconds in _REALTIME_LIMITS
			or isinstance(seconds, int)
			and not isinstance(seconds, bool)
			and 120 <= seconds <= 10800
			and seconds % 60 == 0
		)

	@staticmethod
	def _challenge_path(challenge_id: str, action: str) -> str:
		if not challenge_id:
			raise ValueError("challenge_id must not be empty")
		return f"/api/challenge/{quote(challenge_id, safe='')}/{action}"

	@staticmethod
	def _parse_list(value: Any, opponent_key: str) -> tuple[ChallengeSummary, ...]:
		if not isinstance(value, list):
			raise ValueError("Lichess challenge list is missing an expected array")
		result = []
		for item in value:
			if not isinstance(item, dict) or not isinstance(item.get("id"), str):
				raise ValueError("Lichess challenge entry is missing a valid id")
			person = item.get(opponent_key)
			if not isinstance(person, dict):
				person = {}
			name = person.get("name") or person.get("id") or "Unknown player"
			status = item.get("status", "unknown")
			if not isinstance(name, str) or not isinstance(status, str):
				raise ValueError("Lichess challenge entry contains invalid player or status data")
			result.append(ChallengeSummary(item["id"], name, status, item.get("rated") is True))
		return tuple(result)
