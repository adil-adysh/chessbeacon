from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import aclosing
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from ..application.lichess_platform import CompletedGameSummary, RequestPriority
from ..chess_core.pgn import PGNReview
from ..offline.persistence import write_pgn_atomically
from .async_gateway import AsyncLichessApiGateway
from .gateway import RequestIdentity

PGN_ACCEPT = "application/x-chess-pgn"
NDJSON_ACCEPT = "application/x-ndjson"
JSON_ACCEPT = "application/json"

_DRAW_STATUSES = frozenset({
	"draw",
	"stalemate",
	"insufficientMaterial",
	"threefold",
	"fiftyMoves",
	"agreement",
})


def _player_identity(player_data: Mapping[str, Any] | None, fallback: str) -> tuple[str, str, int | None]:
	if not isinstance(player_data, Mapping):
		return (fallback, fallback.casefold(), None)
	ai_level = player_data.get("aiLevel")
	user = player_data.get("user")
	rating_raw = player_data.get("rating")
	rating = int(rating_raw) if isinstance(rating_raw, int) and not isinstance(rating_raw, bool) else None
	if isinstance(user, Mapping):
		name = user.get("name") or user.get("id") or fallback
		user_id = user.get("id") or str(name)
		return (str(name), str(user_id).casefold(), rating)
	if isinstance(ai_level, int) and not isinstance(ai_level, bool):
		return (f"Stockfish level {ai_level}", f"ai-{ai_level}", rating)
	name_raw = player_data.get("name") or fallback
	return (str(name_raw), str(name_raw).casefold(), rating)


def parse_user_game_ndjson_summary(
	payload: Mapping[str, Any],
	*,
	account_username: str = "",
	account_id: str | None = None,
) -> CompletedGameSummary:
	"""Parse one Lichess NDJSON/JSON game object into a CompletedGameSummary."""
	if not isinstance(payload, Mapping):
		raise TypeError("Lichess game summary must be a JSON object")
	game_id = payload.get("id")
	if not isinstance(game_id, str) or re.fullmatch(r"[A-Za-z0-9]{8}", game_id) is None:
		raise ValueError("Lichess game summary is missing a valid 8-character id")
	created_raw = payload.get("createdAt")
	created_at_ms = int(created_raw) if isinstance(created_raw, int) and not isinstance(created_raw, bool) else 0
	last_move_raw = payload.get("lastMoveAt")
	last_move_at_ms = (
		int(last_move_raw)
		if isinstance(last_move_raw, int) and not isinstance(last_move_raw, bool)
		else created_at_ms
	)
	rated = bool(payload.get("rated", False))
	variant = str(payload.get("variant") or "standard")
	speed = str(payload.get("speed") or "")
	perf = str(payload.get("perf") or speed)
	status = str(payload.get("status") or "unknown")
	winner_raw = payload.get("winner")
	winner = str(winner_raw) if winner_raw in {"white", "black"} else None

	players = payload.get("players")
	white_data = players.get("white") if isinstance(players, Mapping) else None
	black_data = players.get("black") if isinstance(players, Mapping) else None
	white_name, white_id, white_rating = _player_identity(white_data, "White")
	black_name, black_id, black_rating = _player_identity(black_data, "Black")

	target_keys = {
		key.strip().casefold()
		for key in (account_id or "", account_username or "")
		if key and key.strip()
	}
	is_black = bool(target_keys & {black_id, black_name.casefold()})
	is_white = bool(target_keys & {white_id, white_name.casefold()})
	if is_black and not is_white:
		user_color = "black"
		opponent_name = white_name
		opponent_rating = white_rating
	else:
		user_color = "white"
		opponent_name = black_name
		opponent_rating = black_rating

	if winner is not None:
		user_result = "win" if winner == user_color else "loss"
	elif status in _DRAW_STATUSES or status in {"outoftime", "cheat", "variantEnd"}:
		user_result = "draw"
	elif status == "started":
		user_result = "unfinished"
	else:
		user_result = "draw"

	opening = payload.get("opening")
	opening_eco = str(opening["eco"]) if isinstance(opening, Mapping) and isinstance(opening.get("eco"), str) else None
	opening_name = str(opening["name"]) if isinstance(opening, Mapping) and isinstance(opening.get("name"), str) else None

	clock = payload.get("clock")
	clock_initial = (
		int(clock["initial"])
		if isinstance(clock, Mapping) and isinstance(clock.get("initial"), int) and not isinstance(clock.get("initial"), bool)
		else None
	)
	clock_increment = (
		int(clock["increment"])
		if isinstance(clock, Mapping) and isinstance(clock.get("increment"), int) and not isinstance(clock.get("increment"), bool)
		else None
	)
	days_raw = payload.get("daysPerTurn")
	days_per_turn = int(days_raw) if isinstance(days_raw, int) and not isinstance(days_raw, bool) else None

	turns_raw = payload.get("turns")
	if isinstance(turns_raw, int) and not isinstance(turns_raw, bool):
		turns: int | None = turns_raw
	elif isinstance(payload.get("moves"), str) and payload["moves"].strip():
		turns = len(payload["moves"].split())
	else:
		turns = None

	return CompletedGameSummary(
		game_id=game_id,
		created_at_ms=created_at_ms,
		last_move_at_ms=last_move_at_ms,
		rated=rated,
		variant=variant,
		speed=speed,
		perf=perf,
		status=status,
		winner=winner,
		user_color=user_color,
		user_result=user_result,
		white_name=white_name,
		black_name=black_name,
		white_rating=white_rating,
		black_rating=black_rating,
		opponent_name=opponent_name,
		opponent_rating=opponent_rating,
		opening_eco=opening_eco,
		opening_name=opening_name,
		clock_initial_seconds=clock_initial,
		clock_increment_seconds=clock_increment,
		days_per_turn=days_per_turn,
		turns=turns,
	)


class LichessGameHistory:
	"""Fetch and validate completed Lichess games for review, browsing, and PGN files."""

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

	def iter_user_game_summaries(
		self,
		username: str,
		*,
		limit: int = 50,
		since_ms: int | None = None,
		until_ms: int | None = None,
		account_id: str | None = None,
		cancel_event: threading.Event | None = None,
	) -> Iterator[CompletedGameSummary]:
		"""Stream structured NDJSON metadata for a user's completed games."""
		clean_username = _validate_summary_request(username, limit)
		path = f"/api/games/user/{quote(clean_username, safe='')}?{urlencode(_summary_params(limit, since_ms, until_ms))}"
		with self._api.open_text_stream(path, accept=NDJSON_ACCEPT) as stream:
			for line in stream.iter_lines(cancel_event):
				stripped = line.strip()
				if not stripped:
					continue
				try:
					payload = json.loads(stripped)
				except json.JSONDecodeError as error:
					raise ValueError("Lichess user game stream returned invalid JSON") from error
				yield parse_user_game_ndjson_summary(
					payload,
					account_username=clean_username,
					account_id=account_id,
				)

	def fetch_game_summary(
		self,
		game_id: str,
		*,
		account_username: str = "",
		account_id: str | None = None,
	) -> CompletedGameSummary:
		"""Fetch structured JSON metadata for one completed game."""
		if not isinstance(game_id, str) or re.fullmatch(r"[A-Za-z0-9]{8}", game_id) is None:
			raise ValueError("Lichess game ID must be 8 alphanumeric characters")
		raw = self._api.get_text(_summary_export_path(game_id), accept=JSON_ACCEPT)
		try:
			payload = json.loads(raw)
		except json.JSONDecodeError as error:
			raise ValueError("Lichess game summary response was invalid JSON") from error
		return parse_user_game_ndjson_summary(
			payload,
			account_username=account_username,
			account_id=account_id,
		)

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


class AsyncLichessGameHistory:
	"""Coroutine completed-game reads for the repository refresh path.

	Only the two reads the repository needs are here: the recent/older batch and
	the single game-finish lookup. PGN export and file download stay in
	:class:`LichessGameHistory` until their dialog call sites become coroutines,
	so nothing is duplicated speculatively.

	The batch read is deliberately not deduplicated: two consumers must not share
	one answer, and Lichess counts each ``/api/games/user`` stream against the
	rate limit. ``should_stop`` lets the repository abandon a batch as soon as
	the account or session generation changes, instead of downloading rows it
	would have to discard; the stream is closed in the same step by
	``aclosing``.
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

	async def iter_user_game_summaries(
		self,
		username: str,
		*,
		limit: int = 50,
		since_ms: int | None = None,
		until_ms: int | None = None,
		account_id: str | None = None,
		priority: RequestPriority = RequestPriority.FOREGROUND,
		should_stop: Callable[[], bool] | None = None,
	) -> tuple[CompletedGameSummary, ...]:
		"""Collect one bounded batch of completed-game metadata."""
		clean_username = _validate_summary_request(username, limit)
		params = _summary_params(limit, since_ms, until_ms)
		path = f"/api/games/user/{quote(clean_username, safe='')}?{urlencode(params)}"

		async def collect() -> tuple[CompletedGameSummary, ...]:
			items: list[CompletedGameSummary] = []
			async with aclosing(self._api.iter_ndjson(path, accept=NDJSON_ACCEPT)) as events:
				async for payload in events:
					items.append(
						parse_user_game_ndjson_summary(
							payload,
							account_username=clean_username,
							account_id=account_id,
						)
					)
					if should_stop is not None and should_stop():
						break
			return tuple(items)

		if self._gateway is None:
			return await collect()
		return await self._gateway.execute(
			RequestIdentity(
				method="GET",
				endpoint="/api/games/user",
				params=tuple(params),
				accept=NDJSON_ACCEPT,
				account_partition=self._account_id or account_id or "account",
				auth_partition="authenticated",
				semantics="read",
			),
			collect,
			priority=priority,
			deduplicable=False,
		)

	async def fetch_game_summary(
		self,
		game_id: str,
		*,
		account_username: str = "",
		account_id: str | None = None,
		priority: RequestPriority = RequestPriority.RECONCILIATION,
	) -> CompletedGameSummary:
		"""Fetch structured JSON metadata for one completed game."""
		if not isinstance(game_id, str) or re.fullmatch(r"[A-Za-z0-9]{8}", game_id) is None:
			raise ValueError("Lichess game ID must be 8 alphanumeric characters")
		path = _summary_export_path(game_id)

		async def fetch() -> CompletedGameSummary:
			# ``parse_user_game_ndjson_summary`` is the one validator for both
			# models: it rejects a payload without a valid id, so the coroutine
			# path cannot accept a shape the thread path refuses.
			payload = await self._api.get_json(path)
			return parse_user_game_ndjson_summary(
				payload,
				account_username=account_username,
				account_id=account_id,
			)

		if self._gateway is None:
			return await fetch()
		return await self._gateway.execute(
			RequestIdentity(
				method="GET",
				endpoint=f"/game/export/{game_id}",
				params=(("clocks", "true"), ("moves", "false"), ("opening", "true"), ("pgnInJson", "false")),
				accept=JSON_ACCEPT,
				account_partition=self._account_id or account_id or "account",
				auth_partition="authenticated",
				semantics="read",
			),
			fetch,
			priority=priority,
			deduplicable=False,
		)


class AsyncLichessGameExport:
	"""Coroutine fetch of one completed-game PGN export.

	The text is returned *unvalidated*: the repository parses and persists it off
	the loop, so parsing a long game cannot delay other tasks. That keeps the
	coroutine to one cancellable request, which is the whole point of moving the
	download off a blocked worker thread.
	"""

	def __init__(
		self,
		api,
		*,
		gateway: AsyncLichessApiGateway | None = None,
		account_id: str | None = None,
		credentialed: bool | None = None,
	):
		self._api = api
		self._gateway = gateway
		self._account_id = account_id
		# The dedupe identity must describe the credential that will be sent, not
		# the account the caller was signed in as: an account-scoped request whose
		# client has gone away is a public request and must not share a
		# single-flight entry with an authenticated one.
		self._credentialed = account_id is not None if credentialed is None else credentialed

	async def fetch_pgn(
		self,
		game_id: str,
		*,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> str:
		"""Download one game export as PGN text."""
		if not isinstance(game_id, str) or re.fullmatch(r"[A-Za-z0-9]{8}", game_id) is None:
			raise ValueError("Lichess game ID must be 8 alphanumeric characters")
		path = f"/game/export/{game_id}"

		async def fetch() -> str:
			text = await self._api.get_text(path, accept=PGN_ACCEPT)
			if not text.strip():
				raise ValueError("Lichess returned an empty game export")
			return text

		if self._gateway is None:
			return await fetch()
		return await self._gateway.execute(
			RequestIdentity(
				method="GET",
				endpoint=f"/game/export/{game_id}",
				accept=PGN_ACCEPT,
				account_partition=self._account_id or "public",
				auth_partition="authenticated" if self._credentialed else "public",
				semantics="read",
			),
			fetch,
			priority=priority,
			deduplicable=True,
		)


def _validate_summary_request(username: str, limit: int) -> str:
	"""Validate the shared completed-games request inputs; return the clean username."""
	if not username or not username.strip():
		raise ValueError("username must not be empty")
	if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
		raise ValueError("limit must be from 1 to 500 games")
	return username.strip()


def _summary_params(
	limit: int,
	since_ms: int | None,
	until_ms: int | None,
) -> list[tuple[str, str]]:
	"""Build the incremental window query shared by both completed-game clients."""
	params: list[tuple[str, str]] = [
		("max", str(limit)),
		("finished", "true"),
		("sort", "dateDesc"),
		("clocks", "true"),
		("opening", "true"),
		("moves", "false"),
		("pgnInJson", "false"),
	]
	if since_ms is not None:
		params.append(("since", str(max(0, int(since_ms)))))
	if until_ms is not None:
		params.append(("until", str(max(0, int(until_ms)))))
	return params


def _summary_export_path(game_id: str) -> str:
	"""The JSON summary query for one game, shared by both clients."""
	return f"/game/export/{game_id}?clocks=true&opening=true&moves=false&pgnInJson=false"
