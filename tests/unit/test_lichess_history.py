from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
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


def test_import_game_validates_pgn_and_opens_it_in_shared_review_controller() -> None:
	api = FakeAPI()
	controller = ChessController()
	history = LichessGameHistory(api, controller)
	review = history.import_game("abcd1234")
	assert review.move_history[0].san == "e4"
	assert controller.mode.value == "pgnReview"
	assert [move.san for move in controller.get_move_history()] == ["e4", "e5"]
	assert api.text_calls == [("/game/export/abcd1234", "application/x-chess-pgn")]


def test_user_game_export_is_bounded_and_requests_completed_pgn_only() -> None:
	api = FakeAPI()
	history = LichessGameHistory(api, ChessController())
	assert history.open_user_games("Chess User", limit=25) == "game-export-stream"
	assert api.stream_calls == [
		("/api/games/user/Chess%20User?max=25&finished=true&sort=dateDesc", "application/x-chess-pgn")
	]
