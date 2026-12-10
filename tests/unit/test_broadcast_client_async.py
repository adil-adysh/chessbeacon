"""The coroutine official-broadcast client's authenticated reads.

These cover the four reads the browser used to drive from worker threads: the
tournament and round details, the round PGN export and the cross-broadcast
search. Each goes through the coroutine scheduler with the account partition and
the ``study:read`` credential, shares the platform memory cache with the thread
client, and is cancellable by the task that owns it.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	RequestPriority,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import (
	AsyncLichessBroadcastClient,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.cache import LichessDataCache

_TOURNAMENT = {
	"tour": {
		"id": "tour0001",
		"name": "Event",
		"slug": "event",
		"url": "https://lichess.org/broadcast/event/tour0001",
		"dates": [1767225600000],
	},
	"rounds": [
		{
			"id": "round001",
			"name": "Round 1",
			"slug": "round-1",
			"url": "https://lichess.org/broadcast/event/round-1/round001",
			"ongoing": True,
		}
	],
	"defaultRoundId": "round001",
}

_ROUND = {
	"round": {
		"id": "round001",
		"name": "Round 1",
		"slug": "round-1",
		"url": "https://lichess.org/broadcast/event/round-1/round001",
		"ongoing": True,
	},
	"games": [
		{
			"id": "game0001",
			"name": "Player A - Player B",
			"status": "*",
			"players": [{"name": "Player A"}, {"name": "Player B"}],
		}
	],
}

_SEARCH = {
	"currentPage": 1,
	"maxPerPage": 15,
	"previousPage": None,
	"nextPage": None,
	"currentPageResults": [
		{
			"tour": {
				"id": "tour0001",
				"name": "World Chess Championship",
				"url": "https://lichess.org/broadcast/world-championship/tour0001",
			},
			"round": None,
		}
	],
}

_PGN = (
	'[Event "Round"]\n[GameURL "https://lichess.org/broadcast/a/b/round001/game0001"]\n'
	'[White "A"]\n[Black "B"]\n\n1. e4 *\n'
)


class FakeAuthenticatedClient:
	"""Stands in for ``AsyncAuthenticatedLichessClient`` at the port boundary."""

	def __init__(self, *, json_payloads=None, text_payload="") -> None:
		self.json_payloads = dict(json_payloads or {})
		self.text_payload = text_payload
		self.json_paths: list[str] = []
		self.text_paths: list[tuple[str, str]] = []
		self.hold: asyncio.Event | None = None

	async def get_json(self, path: str):
		self.json_paths.append(path)
		if self.hold is not None:
			await self.hold.wait()
		return self.json_payloads[path]

	async def get_text(self, path: str, *, accept: str = "text/plain") -> str:
		self.text_paths.append((path, accept))
		if self.hold is not None:
			await self.hold.wait()
		return self.text_payload


class RecordingGateway:
	"""Records the scheduled identity, then runs the work inline."""

	def __init__(self) -> None:
		self.identities = []
		self.priorities = []
		self.deduplicable = []

	async def execute(self, identity, work, *, priority=None, deduplicable=None):
		self.identities.append(identity)
		self.priorities.append(priority)
		self.deduplicable.append(deduplicable)
		return await work()


def _client(*, authenticated=None, gateway=None, cache=None) -> AsyncLichessBroadcastClient:
	return AsyncLichessBroadcastClient(
		object(),
		authenticated_client=authenticated,
		cache=cache,
		gateway=gateway,
		account_id="user-1",
	)


def test_get_round_is_scheduled_with_the_account_partition_and_credential() -> None:
	authenticated = FakeAuthenticatedClient(json_payloads={"/api/broadcast/-/-/round001": _ROUND})
	gateway = RecordingGateway()
	client = _client(authenticated=authenticated, gateway=gateway)

	details = asyncio.run(client.get_round("round001"))

	assert details.round.id == "round001"
	assert details.games[0].white.name == "Player A"
	assert authenticated.json_paths == ["/api/broadcast/-/-/round001"]
	identity = gateway.identities[0]
	assert identity.endpoint == "/api/broadcast/-/-/round001"
	assert identity.auth_partition == "study:read"
	assert identity.account_partition == "user-1"
	assert gateway.deduplicable == [True]
	assert gateway.priorities == [RequestPriority.FOREGROUND]


def test_get_tournament_and_round_details_share_one_cache_with_the_thread_client() -> None:
	cache = LichessDataCache(capacity=8)
	authenticated = FakeAuthenticatedClient(
		json_payloads={
			"/api/broadcast/tour0001": _TOURNAMENT,
			"/api/broadcast/-/-/round001": _ROUND,
		}
	)
	client = _client(authenticated=authenticated, cache=cache)

	first = asyncio.run(client.get_tournament("tour0001"))
	second = asyncio.run(client.get_tournament("tour0001"))
	round_first = asyncio.run(client.get_round("round001"))
	round_second = asyncio.run(client.get_round("round001"))

	assert first.default_round_id == second.default_round_id == "round001"
	assert round_first.round.id == round_second.round.id == "round001"
	# Cache-only on the second call: one wire request per read, per resource.
	assert authenticated.json_paths == [
		"/api/broadcast/tour0001",
		"/api/broadcast/-/-/round001",
	]
	# Force refresh bypasses the shared cache.
	asyncio.run(client.get_tournament("tour0001", force_refresh=True))
	assert authenticated.json_paths.count("/api/broadcast/tour0001") == 2


def test_get_round_pgn_requests_clocks_and_returns_validated_games() -> None:
	authenticated = FakeAuthenticatedClient(text_payload=_PGN)
	gateway = RecordingGateway()
	client = _client(authenticated=authenticated, gateway=gateway)

	games = asyncio.run(client.get_round_pgn("round001"))

	assert games[0].game_id == "game0001"
	assert authenticated.text_paths == [
		("/api/broadcast/round/round001.pgn?clocks=1", "application/x-chess-pgn")
	]
	identity = gateway.identities[0]
	assert identity.endpoint == "/api/broadcast/round/round001.pgn"
	assert identity.params == (("clocks", "1"),)
	assert identity.accept == "application/x-chess-pgn"


def test_get_round_pgn_rejects_a_body_that_parses_into_no_game() -> None:
	# The same contract as the thread client: a body that is not a broadcast PGN
	# raises rather than publishing an empty round silently.
	authenticated = FakeAuthenticatedClient(text_payload="not a PGN")
	client = _client(authenticated=authenticated)

	with pytest.raises(ValueError):
		asyncio.run(client.get_round_pgn("round001"))

	# A whitespace-only body is a valid empty answer for a round without games.
	empty = FakeAuthenticatedClient(text_payload="  \n")
	assert asyncio.run(_client(authenticated=empty).get_round_pgn("round001")) == ()


def test_search_uses_the_documented_query_and_page_and_caches_per_query() -> None:
	cache = LichessDataCache(capacity=8)
	authenticated = FakeAuthenticatedClient(
		json_payloads={
			"/api/broadcast/search?q=World+Chess+Championship&page=1": _SEARCH,
		}
	)
	client = _client(authenticated=authenticated, cache=cache)

	first = asyncio.run(client.search("World Chess Championship"))
	second = asyncio.run(client.search("World Chess Championship"))

	assert first.events[0].name == "World Chess Championship"
	assert second.events[0].name == "World Chess Championship"
	assert authenticated.json_paths == ["/api/broadcast/search?q=World+Chess+Championship&page=1"]


def test_authenticated_reads_require_a_credential_and_validate_their_arguments() -> None:
	client = _client(authenticated=None)

	with pytest.raises(PermissionError, match="study:read"):
		asyncio.run(client.get_round("round001"))
	with pytest.raises(PermissionError, match="study:read"):
		asyncio.run(client.get_tournament("tour0001"))
	with pytest.raises(PermissionError, match="study:read"):
		asyncio.run(client.get_round_pgn("round001"))
	with pytest.raises(PermissionError, match="study:read"):
		asyncio.run(client.search("World Chess Championship"))

	authenticated = FakeAuthenticatedClient()
	client = _client(authenticated=authenticated)
	# An invalid identifier never reaches the network.
	with pytest.raises(ValueError, match="broadcast round id is invalid"):
		asyncio.run(client.get_round("bad"))
	with pytest.raises(ValueError, match="broadcast tournament id is invalid"):
		asyncio.run(client.get_tournament("../etc/passwd"))
	# The pagination contract is the same as the thread client's.
	with pytest.raises(ValueError, match="1 to 100"):
		asyncio.run(client.search(" "))
	with pytest.raises(ValueError, match="page"):
		asyncio.run(client.search("World Chess Championship", page=21))
	assert authenticated.json_paths == []
	assert authenticated.text_paths == []


def test_a_cancelled_read_stops_before_the_payload_is_parsed() -> None:
	async def scenario() -> None:
		authenticated = FakeAuthenticatedClient()
		authenticated.hold = asyncio.Event()
		client = _client(authenticated=authenticated)
		task = asyncio.create_task(client.get_round("round001"))
		for _ in range(50):
			if authenticated.json_paths:
				break
			await asyncio.sleep(0)
		assert authenticated.json_paths == ["/api/broadcast/-/-/round001"]
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task
		# Nothing was cached: an abandoned read must not publish a result.
		assert client._cache.get_fresh(client._detail_cache_key("round", "round001")) is None

	asyncio.run(scenario())


def test_a_gateway_failure_propagates_unwrapped() -> None:
	authenticated = FakeAuthenticatedClient()

	class FailingGateway:
		async def execute(self, identity, work, *, priority=None, deduplicable=None):
			raise OSError("network down")

	client = _client(authenticated=authenticated, gateway=FailingGateway())

	with pytest.raises(OSError, match="network down"):
		asyncio.run(client.get_round("round001"))


def test_the_search_payload_survives_a_round_trip_through_json() -> None:
	# The parser is shared with the thread client, so a JSON payload the
	# authenticated client returns is enough to prove the wiring.
	payload = json.loads(json.dumps(_SEARCH))
	authenticated = FakeAuthenticatedClient(
		json_payloads={"/api/broadcast/search?q=event&page=2": dict(payload, currentPage=2)}
	)
	client = _client(authenticated=authenticated)

	page = asyncio.run(client.search("event", page=2))

	assert page.current_page == 2
	assert page.query == "event"
	assert [item.id for item in page.events] == ["tour0001"]
