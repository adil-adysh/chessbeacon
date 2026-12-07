from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.game_history import LichessGameHistory

PGN = '[Event "Lichess game"]\n[Site "https://lichess.org/abcd1234"]\n\n1. e4 e5 *\n'


class FakeAPI:
	def __init__(self):
		self.text_calls = []
		self.stream_calls = []

	def get_text(self, path, *, accept):
		self.text_calls.append((path, accept))
		return PGN

	def open_text_stream(self, path, *, accept):
		self.stream_calls.append((path, accept))
		return "game-export-stream"


def test_fetch_game_validates_the_export_without_touching_a_review_controller() -> None:
	api = FakeAPI()
	history = LichessGameHistory(api)

	assert history.fetch_game("abcd1234") == PGN
	assert api.text_calls == [("/game/export/abcd1234", "application/x-chess-pgn")]


def test_fetch_game_rejects_invalid_notation_and_bad_identifiers() -> None:
	api = FakeAPI()
	history = LichessGameHistory(api)
	api.get_text = lambda path, *, accept: '[Event "Broken"]\n\n1. e4 XyZ *'

	with pytest.raises(ValueError):
		history.fetch_game("abcd1234")
	with pytest.raises(ValueError):
		history.fetch_game("short")


def test_user_game_export_is_bounded_and_requests_completed_pgn_only() -> None:
	api = FakeAPI()
	history = LichessGameHistory(api)
	assert history.open_user_games("Chess User", limit=25) == "game-export-stream"
	assert api.stream_calls == [
		("/api/games/user/Chess%20User?max=25&finished=true&sort=dateDesc", "application/x-chess-pgn")
	]
