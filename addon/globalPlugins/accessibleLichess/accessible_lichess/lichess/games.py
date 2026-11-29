from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OngoingGame:
	game_id: str
	color: str
	is_my_turn: bool
	rated: bool
	variant: str
	opponent: str
	fen: str


class LichessGames:
	"""Small authenticated account-game discovery API."""

	def __init__(self, api):
		self._api = api

	def list_ongoing(self, *, limit: int = 10) -> tuple[OngoingGame, ...]:
		if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
			raise ValueError("limit must be from 1 to 50 games")
		data = self._api.get_json(f"/api/account/playing?nb={limit}")
		if not isinstance(data, dict) or not isinstance(data.get("nowPlaying"), list):
			raise ValueError("Lichess ongoing games response is malformed")
		games = []
		for item in data["nowPlaying"]:
			if not isinstance(item, dict) or not isinstance(item.get("gameId"), str):
				raise ValueError("Ongoing game is missing a valid gameId")
			color, is_my_turn, rated = item.get("color"), item.get("isMyTurn"), item.get("rated")
			variant, opponent, fen = item.get("variant"), item.get("opponent"), item.get("fen")
			if color not in {"white", "black"} or not isinstance(is_my_turn, bool) or not isinstance(rated, bool):
				raise ValueError("Ongoing game contains invalid color, turn, or rated data")
			if not isinstance(variant, dict) or not isinstance(variant.get("key"), str):
				raise ValueError("Ongoing game is missing a valid variant")
			if not isinstance(opponent, dict) or not isinstance(opponent.get("username"), str):
				raise ValueError("Ongoing game is missing opponent information")
			if not isinstance(fen, str):
				raise ValueError("Ongoing game is missing its FEN")
			games.append(OngoingGame(item["gameId"], color, is_my_turn, rated, variant["key"], opponent["username"], fen))
		return tuple(games)
