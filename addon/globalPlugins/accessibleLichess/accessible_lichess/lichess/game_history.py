from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

from ..chess_core.pgn import PGNReview
from ..offline.persistence import write_pgn_atomically

PGN_ACCEPT = "application/x-chess-pgn"


class LichessGameHistory:
	"""Fetch and validate completed Lichess games for review and PGN files."""

	def __init__(self, api):
		self._api = api

	def save_game(self, game_id: str, path: str | Path) -> Path:
		pgn = self.fetch_game(game_id)
		return write_pgn_atomically(path, pgn)

	def open_user_games(self, username: str, *, limit: int = 50):
		if not username or not username.strip():
			raise ValueError("username must not be empty")
		if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
			raise ValueError("limit must be from 1 to 500 games")
		path = f"/api/games/user/{quote(username.strip(), safe='')}?max={limit}&finished=true&sort=dateDesc"
		return self._api.open_text_stream(path, accept=PGN_ACCEPT)

	def _fetch_game(self, game_id: str) -> str:
		if not isinstance(game_id, str) or re.fullmatch(r"[A-Za-z0-9]{8}", game_id) is None:
			raise ValueError("Lichess game ID must be 8 alphanumeric characters")
		pgn = self._api.get_text(f"/game/export/{game_id}", accept=PGN_ACCEPT)
		if not pgn.strip():
			raise ValueError("Lichess returned an empty game export")
		return pgn

	def fetch_game(self, game_id: str) -> str:
		"""Fetch and validate one game export without changing the review controller."""
		pgn = self._fetch_game(game_id)
		PGNReview.from_text(pgn)
		return pgn
