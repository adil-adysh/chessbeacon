from __future__ import annotations

import re
from pathlib import Path

from .persistence import LoadedGame, parse_pgn_collection, serialize_session_state, write_pgn_atomically


class OfflineGameArchive:
	"""Persistent archive of completed offline games, stored as one PGN per game."""

	def __init__(self, directory: str | Path):
		self.directory = Path(directory)

	def path_for(self, session_id: str) -> Path:
		name = re.sub(r"[^A-Za-z0-9_-]", "_", session_id).strip("_")
		if not name:
			raise ValueError("session_id must contain a filename-safe character")
		return self.directory / f"{name}.pgn"

	def save_state(self, session_id: str, persistence_state: tuple) -> Path:
		self.directory.mkdir(parents=True, exist_ok=True)
		return write_pgn_atomically(
			self.path_for(session_id),
			serialize_session_state(persistence_state),
		)

	def load_all(self) -> tuple[LoadedGame, ...]:
		games: list[LoadedGame] = []
		if not self.directory.exists():
			return ()
		for path in sorted(self.directory.glob("*.pgn"), key=lambda item: item.name.casefold()):
			games.extend(parse_pgn_collection(path.read_text(encoding="utf-8-sig")))
		return tuple(games)
