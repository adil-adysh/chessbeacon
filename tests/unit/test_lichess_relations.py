"""Deterministic tests for the Lichess social API adapter."""
from __future__ import annotations

import asyncio
from urllib.parse import parse_qs, urlsplit

import pytest

from globalPlugins.accessibleLichess.accessible_lichess.lichess.relations import (
	AsyncLichessRelations, FollowedPlayer, PlayerPresence,
)


class Gateway:
	def __init__(self):
		self.calls = []

	async def execute(self, identity, work, **kwargs):
		self.calls.append((identity, kwargs))
		return await work()


class Client:
	def __init__(self):
		self.calls = []
		self.records = [{"id": "alice", "username": "Alice", "title": "IM"}]

	async def iter_ndjson(self, path):
		self.calls.append(path)
		for item in self.records:
			yield item

	async def get_json(self, path):
		self.calls.append(path)
		parts = urlsplit(path)
		params = parse_qs(parts.query)
		if parts.path == "/api/player/autocomplete":
			return ["Alice", "Alice", "Alice2"]
		return [{"id": name, "name": name, "online": True,
			"playing": True, "playingId": "abcdefgh"}
			for name in params["ids"][0].split(",")]

	async def post(self, path):
		self.calls.append(path)
		return b'{"ok":true}'


def setup():
	client, gateway = Client(), Gateway()
	return client, gateway, AsyncLichessRelations(client, gateway, account_id="Owner")


def test_following_is_streamed_and_deduplicated():
	client, gateway, service = setup()
	client.records *= 2
	assert asyncio.run(service.following()) == (FollowedPlayer("alice", "Alice", "IM"),)
	identity, _ = gateway.calls[0]
	assert identity.account_partition == "owner"
	assert identity.auth_partition == "follow:read"
	assert identity.accept == "application/x-ndjson"


def test_search_and_invalid_short_term():
	client, gateway, service = setup()
	assert asyncio.run(service.search("Alice")) == ("Alice", "Alice2")
	assert parse_qs(urlsplit(client.calls[0]).query)["names"] == ["true"]
	with pytest.raises(ValueError):
		asyncio.run(service.search("abc"))
	assert len(client.calls) == 1


def test_presence_batches_and_deduplicates_ids():
	client, gateway, service = setup()
	names = tuple("user" + str(i) for i in range(101)) + ("USER0",)
	result = asyncio.run(service.presence(names))
	assert len(result) == 101
	assert result[0] == PlayerPresence("user0", "user0", True, True, "abcdefgh")
	assert len(client.calls) == 2
	assert [len(parse_qs(urlsplit(path).query)["ids"][0].split(","))
		for path in client.calls] == [100, 1]


def test_mutations_are_account_scoped_and_not_deduplicated():
	client, gateway, service = setup()
	asyncio.run(service.follow("Alice"))
	asyncio.run(service.unfollow("Alice"))
	assert client.calls == ["/api/rel/follow/alice", "/api/rel/unfollow/alice"]
	for identity, kwargs in gateway.calls:
		assert identity.semantics == "mutation"
		assert identity.auth_partition == "follow:write"
		assert kwargs["deduplicable"] is False
	with pytest.raises(ValueError):
		asyncio.run(service.follow("OWNER"))
	with pytest.raises(ValueError):
		asyncio.run(service.follow("a/b"))
	assert len(client.calls) == 2


def test_failed_request_is_not_swallowed():
	client, gateway, service = setup()
	async def failed(path):
		raise RuntimeError("network error")
	client.post = failed
	with pytest.raises(RuntimeError, match="network error"):
		asyncio.run(service.follow("Alice"))
