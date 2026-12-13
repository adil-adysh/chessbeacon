from __future__ import annotations

from dataclasses import dataclass

import chess

from ..application.lichess_platform import RequestPriority
from .async_gateway import AsyncLichessApiGateway
from .gateway import LichessApiGateway, RequestIdentity


@dataclass(frozen=True)
class OngoingGame:
	game_id: str
	color: str
	is_my_turn: bool
	rated: bool
	variant: str
	opponent: str
	fen: str
	opponent_rating: int | None = None
	speed: str | None = None
	board_compatible: bool | None = None
	last_move: str | None = None
	move_number: int | None = None
	seconds_left: int | None = None
	days_per_turn: int | None = None
	status: str | None = None


def parse_ongoing_games(data: object) -> tuple[OngoingGame, ...]:
	"""Parse ``/api/account/playing`` for both the thread and coroutine clients."""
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
		rating, speed, compatibility = opponent.get("rating"), item.get("speed"), item.get("compat")
		board = compatibility.get("board") if isinstance(compatibility, dict) else None
		last_move = item.get("lastMove")
		seconds_left = item.get("secondsLeft")
		days_per_turn = item.get("daysPerTurn")
		status = item.get("status")
		games.append(OngoingGame(
			item["gameId"], color, is_my_turn, rated, variant["key"], opponent["username"], fen,
			rating if type(rating) is int else None,
			speed if isinstance(speed, str) else None,
			board if isinstance(board, bool) else None,
			last_move if isinstance(last_move, str) and last_move else None,
			_move_number(fen),
			seconds_left if type(seconds_left) is int and seconds_left >= 0 else None,
			days_per_turn if type(days_per_turn) is int and days_per_turn > 0 else None,
			status if isinstance(status, str) else None,
		))
	return tuple(games)


def _move_number(fen: str) -> int | None:
	"""Read the fullmove number without rejecting a malformed optional FEN."""
	if fen == "startpos":
		return 1
	try:
		return chess.Board(fen).fullmove_number
	except ValueError:
		return None


class LichessGames:
	"""Small authenticated account-game discovery API."""

	def __init__(
		self,
		api,
		*,
		gateway: LichessApiGateway | None = None,
		account_id: str | None = None,
	):
		self._api = api
		self._gateway = gateway
		self._account_id = account_id

	def list_ongoing(
		self,
		*,
		limit: int = 10,
		priority: RequestPriority = RequestPriority.RECONCILIATION,
	) -> tuple[OngoingGame, ...]:
		limit = _validated_limit(limit)
		path = f"/api/account/playing?nb={limit}"
		if self._gateway is not None:
			data = self._gateway.execute(
				RequestIdentity(
					method="GET",
					endpoint="/api/account/playing",
					params=(("nb", str(limit)),),
					account_partition=self._account_id or "account",
					auth_partition="authenticated",
					semantics="read",
				),
				lambda: self._api.get_json(path),
				priority=priority,
				deduplicable=False,
			)
		else:
			data = self._api.get_json(path)
		return parse_ongoing_games(data)


class AsyncLichessGames:
	"""Coroutine variant of :class:`LichessGames` for the repository refresh.

	The playing list is deliberately not deduplicated: it is the authoritative
	account reconciliation read, and two consumers must not share one answer.
	"""

	def __init__(
		self,
		api,
		*,
		gateway: AsyncLichessApiGateway | None = None,
		account_id: str | None = None,
	):
		self._api = api
		self._gateway = gateway
		self._account_id = account_id

	async def list_ongoing(
		self,
		*,
		limit: int = 10,
		priority: RequestPriority = RequestPriority.RECONCILIATION,
	) -> tuple[OngoingGame, ...]:
		limit = _validated_limit(limit)
		path = f"/api/account/playing?nb={limit}"
		if self._gateway is not None:
			data = await self._gateway.execute(
				RequestIdentity(
					method="GET",
					endpoint="/api/account/playing",
					params=(("nb", str(limit)),),
					account_partition=self._account_id or "account",
					auth_partition="authenticated",
					semantics="read",
				),
				lambda: self._api.get_json(path),
				priority=priority,
				deduplicable=False,
			)
		else:
			data = await self._api.get_json(path)
		return parse_ongoing_games(data)


def _validated_limit(limit: int) -> int:
	if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
		raise ValueError("limit must be from 1 to 50 games")
	return limit
