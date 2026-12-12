from __future__ import annotations

from dataclasses import dataclass

from ..lichess.tournament_watch import TournamentGame, TournamentWatchEvent


@dataclass(frozen=True)
class SpectatorBoardViewState:
	"""Initial board view values shared by spectator rendering and analysis navigation."""

	focused_square: str = "e4"
	white_at_bottom: bool = True

	@property
	def analysis_square(self) -> str:
		return self.focused_square


@dataclass(frozen=True)
class TournamentGameListState:
	"""Keep a tournament's visible games bound to its current request generation."""

	selected_tournament_id: str | None = None
	request_id: int | None = None
	games: tuple[TournamentGame, ...] = ()

	@property
	def active_request_id(self) -> int | None:
		return self.request_id

	def select_tournament(self, tournament_id: str | None) -> TournamentGameListState:
		if tournament_id == self.selected_tournament_id:
			return self
		return TournamentGameListState(selected_tournament_id=tournament_id)

	def begin_request(self, request_id: int) -> TournamentGameListState:
		if self.selected_tournament_id is None:
			raise ValueError("select a tournament before loading games")
		if not isinstance(request_id, int) or isinstance(request_id, bool) or request_id < 1:
			raise ValueError("request_id must be a positive integer")
		return TournamentGameListState(self.selected_tournament_id, request_id)

	def accepts(self, event: TournamentWatchEvent) -> bool:
		return (
			self.request_id is not None
			and event.request_id == self.request_id
			and event.tournament_id == self.selected_tournament_id
		)

	def add_event(self, event: TournamentWatchEvent) -> TournamentGameListState:
		if not self.accepts(event) or event.kind != "game" or event.game is None:
			return self
		if any(game.game_id == event.game.game_id for game in self.games):
			return self
		return TournamentGameListState(
			self.selected_tournament_id,
			self.request_id,
			self.games + (event.game,),
		)

	def finish_request(self, event: TournamentWatchEvent) -> TournamentGameListState:
		if not self.accepts(event):
			return self
		return TournamentGameListState(self.selected_tournament_id, games=self.games)
