from __future__ import annotations

import asyncio

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.games import (
	AsyncLichessGames,
	LichessGames,
)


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


class FakeAsyncAPI:
	def __init__(self, result):
		self.result = result
		self.calls = []

	async def get_json(self, path):
		self.calls.append(path)
		return self.result


class RecordingAsyncGateway:
	def __init__(self):
		self.calls = []

	async def execute(self, identity, work, *, priority=None, deduplicable=None):
		self.calls.append((identity, priority, deduplicable))
		return await work()


def test_async_list_ongoing_parses_and_is_never_deduplicated() -> None:
	payload = {
		"nowPlaying": [
			{
				"gameId": "abcd1234",
				"color": "white",
				"isMyTurn": True,
				"rated": True,
				"variant": {"key": "standard"},
				"opponent": {"username": "Opponent"},
				"fen": "startpos",
			}
		]
	}
	api = FakeAsyncAPI(payload)
	gateway = RecordingAsyncGateway()
	games = asyncio.run(
		AsyncLichessGames(api, gateway=gateway, account_id="me").list_ongoing(limit=5)
	)
	assert [game.game_id for game in games] == ["abcd1234"]
	identity, _priority, deduplicable = gateway.calls[0]
	assert identity.endpoint == "/api/account/playing"
	assert identity.params == (("nb", "5"),)
	assert identity.account_partition == "me"
	assert deduplicable is False
	assert api.calls == ["/api/account/playing?nb=5"]


def test_async_list_ongoing_rejects_malformed_entries() -> None:
	with pytest.raises(ValueError, match="gameId"):
		asyncio.run(AsyncLichessGames(FakeAsyncAPI({"nowPlaying": [{"color": "white"}]})).list_ongoing())
