from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.games import LichessGames


class FakeAPI:
	def __init__(self, result):
		self.result = result
		self.calls = []

	def get_json(self, path):
		self.calls.append(path)
		return self.result


def test_list_ongoing_games_parses_account_playing_endpoint() -> None:
	api = FakeAPI({"nowPlaying": [{
		"gameId": "abcd1234", "color": "white", "isMyTurn": True, "rated": True,
		"variant": {"key": "standard"}, "opponent": {"username": "Opponent"}, "fen": "startpos",
	}], "nbMyTurn": 1})
	games = LichessGames(api).list_ongoing()
	assert len(games) == 1
	assert (games[0].game_id, games[0].opponent, games[0].is_my_turn) == ("abcd1234", "Opponent", True)
	assert api.calls == ["/api/account/playing?nb=10"]


def test_list_ongoing_games_rejects_malformed_entries() -> None:
	with pytest.raises(ValueError, match="gameId"):
		LichessGames(FakeAPI({"nowPlaying": [{"color": "white"}]})).list_ongoing()
