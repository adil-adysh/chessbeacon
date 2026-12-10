"""Structural service contracts for broadcast discovery and background work."""

from __future__ import annotations

import threading
from collections.abc import Callable
from threading import Event
from typing import Protocol, TypeVar

from ..sessions.broadcast_round import RoundStreamService
from .broadcast_models import (
	BroadcastGame,
	BroadcastRoundDetails,
	BroadcastSearchPage,
	BroadcastTournament,
)

_Result = TypeVar("_Result")


class BroadcastDiscoveryPort(Protocol):
	def list_official(self, cancel_event: Event, *, force_refresh: bool = False) -> tuple[BroadcastTournament, ...]: ...

	def search(self, query: str, page: int = 1, *, force_refresh: bool = False) -> BroadcastSearchPage: ...

	def get_tournament(self, tournament_id: str, *, force_refresh: bool = False) -> BroadcastTournament: ...

	def get_round(self, round_id: str, *, force_refresh: bool = False) -> BroadcastRoundDetails: ...

	def get_round_pgn(self, round_id: str, *, force_refresh: bool = False) -> tuple[BroadcastGame, ...]: ...


class AsyncBroadcastDiscoveryPort(Protocol):
	"""Coroutine twin of :class:`BroadcastDiscoveryPort`.

	The browser submits these on the application runtime when one exists, so a
	detail, PGN or search read costs no thread and is cancelled by cancelling the
	task that owns it.
	"""

	async def list_official(
		self, *, force_refresh: bool = False
	) -> tuple[BroadcastTournament, ...]: ...

	async def search(
		self, query: str, page: int = 1, *, force_refresh: bool = False
	) -> BroadcastSearchPage: ...

	async def get_tournament(
		self, tournament_id: str, *, force_refresh: bool = False
	) -> BroadcastTournament: ...

	async def get_round(
		self, round_id: str, *, force_refresh: bool = False
	) -> BroadcastRoundDetails: ...

	async def get_round_pgn(
		self, round_id: str, *, force_refresh: bool = False
	) -> tuple[BroadcastGame, ...]: ...


class BroadcastExecutor(Protocol):
	"""Run a task off the UI thread and deliver its result through a UI-safe callback."""

	def submit(
		self,
		task: Callable[[], _Result],
		complete: Callable[[_Result | None, Exception | None], None],
	) -> None: ...


class ThreadBroadcastExecutor:
	"""Small daemon-thread runner with an injected UI-safe completion dispatcher."""

	def __init__(self, dispatch: Callable[[Callable[[], None]], None]):
		self._dispatch = dispatch

	def submit(
		self,
		task: Callable[[], _Result],
		complete: Callable[[_Result | None, Exception | None], None],
	) -> None:
		def run() -> None:
			try:
				result = task()
			except Exception as error:  # noqa: BLE001 - async boundary returns all task failures
				self._dispatch(lambda error=error: complete(None, error))
			else:
				self._dispatch(lambda: complete(result, None))

		threading.Thread(target=run, name="ChessBeaconBroadcastOperation", daemon=True).start()


class BroadcastRoundSessionPort(Protocol):
	@property
	def active_service(self) -> RoundStreamService | None: ...

	def snapshot(self) -> object: ...

	def drain_events(self, limit: int = 256) -> tuple[object, ...]: ...

	def subscribe(self, listener: Callable[[object], None]) -> Callable[[], None]: ...

	def open_round(self, client: object, round_id: str, *, account_id: str | None = None) -> int: ...

	def retry(self, client: object | None = None) -> bool: ...

	def install_completed_games(self, round_id: str, games: tuple[BroadcastGame, ...]) -> int: ...

	def apply_confirmed_game(self, game: object, *, allow_correction: bool = False) -> object | None: ...

	def apply_stream_events(self, events: tuple[object, ...], *, generation: int) -> object: ...

	def deactivate(self) -> None: ...

	def close(self) -> None: ...


class BroadcastAccountPort(Protocol):
	@property
	def account_id(self) -> str | None: ...

	@property
	def account_control_state(self) -> object: ...

	def authenticated_client(self) -> object | None: ...

	def connect_account(self) -> None: ...

	def disconnect_account(self) -> None: ...
