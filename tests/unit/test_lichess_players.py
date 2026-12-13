"""Deterministic tests for player search, profiles and batch lookups."""
from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.players import (
	AsyncLichessPlayers,
	LichessPlayers,
	PerfRating,
	PlayerHit,
	PlayerProfile,
	parse_player_hits,
	parse_player_profile,
)

AUTOCOMPLETE = {"result": [
	{"id": "alice", "name": "Alice", "title": "IM", "online": True},
	{"id": "alice2", "name": "Alice2", "online": False},
	{"id": "alice", "name": "Alice", "title": "IM", "online": True},
]}

PROFILE = {
	"id": "Alice", "username": "Alice", "title": "IM", "online": True,
	"playing": False, "patron": True,
	"profile": {"bio": " Chess player ", "country": "IN"},
	"createdAt": 1000, "seenAt": 2000,
	"count": {"all": 42},
	"perfs": {
		"blitz": {"rating": 1500, "provisional": True, "games": 12},
		"rapid": {"rating": 1600, "games": 30},
		"bullet": {"rating": 4001},
	},
}


def _response(path):
	parts = urlsplit(path)
	if parts.path == "/api/player/autocomplete":
		return AUTOCOMPLETE
	if parts.path.startswith("/api/user/"):
		return PROFILE
	raise AssertionError(path)


def _batch(value):
	return [
		{"id": name, "username": name.title(), "perfs": {"blitz": {"rating": 1200 + index}}}
		for index, name in enumerate(value.split(","))
	]


class Gateway:
	def __init__(self):
		self.calls = []

	async def execute(self, identity, work, **kwargs):
		self.calls.append((identity, kwargs))
		return await work()


class SyncGateway:
	def __init__(self):
		self.calls = []

	def execute(self, identity, work, **kwargs):
		self.calls.append((identity, kwargs))
		return work()


class Client:
	def __init__(self):
		self.calls = []

	async def get_json(self, path):
		self.calls.append(("GET", path))
		return _response(path)

	async def post_text(self, path, value, content_type="text/plain"):
		self.calls.append(("POST", path, value))
		return _batch(value)


class SyncClient:
	def __init__(self):
		self.calls = []

	def get_json(self, path):
		self.calls.append(("GET", path))
		return _response(path)

	def post_text(self, path, value, content_type="text/plain"):
		self.calls.append(("POST", path, value))
		return _batch(value)


def test_search_requests_objects_and_deduplicates():
	client, gateway = SyncClient(), SyncGateway()
	service = LichessPlayers(client, gateway=gateway, account_id="Owner")
	hits = service.search(" Alice ")
	assert hits == (
		PlayerHit("alice", "Alice", "IM", True),
		PlayerHit("alice2", "Alice2", None, False),
	)
	identity, _ = gateway.calls[0]
	assert identity.endpoint == "/api/player/autocomplete"
	assert ("object", "true") in identity.params
	with pytest.raises(ValueError, match="at least 4"):
		service.search("abc")


def test_profile_parses_optional_fields_and_ratings():
	client = SyncClient()
	profile = LichessPlayers(client).profile("Alice")
	assert profile.id == "alice"
	assert profile.username == "Alice"
	assert profile.title == "IM"
	assert profile.online is True
	assert profile.playing is False
	assert profile.patron is True
	assert profile.bio == "Chess player"
	assert profile.country == "IN"
	assert profile.created_at_ms == 1000
	assert profile.last_seen_at_ms == 2000
	assert profile.total_games == 42
	assert profile.ratings == (
		PerfRating("blitz", 1500, True, 12),
		PerfRating("rapid", 1600, False, 30),
	)


def test_batch_profiles_preserve_request_order_and_validate_limit():
	client = SyncClient()
	service = LichessPlayers(client)
	profiles = service.profiles(("Alice", "BOB", "alice"))
	assert [profile.username for profile in profiles] == ["Alice", "Bob"]
	assert client.calls[-1] == ("POST", "/api/users?profile=true", "alice,bob")
	with pytest.raises(ValueError, match="300"):
		service.profiles(tuple("user" + str(i) for i in range(301)))
	with pytest.raises(ValueError):
		service.profiles(())


def test_async_adapter_uses_the_coroutine_gateway():
	client, gateway = Client(), Gateway()
	hits = asyncio.run(AsyncLichessPlayers(client, gateway=gateway).search("Alice"))
	assert [hit.id for hit in hits] == ["alice", "alice2"]
	assert gateway.calls[0][0].endpoint == "/api/player/autocomplete"


def test_invalid_responses_are_rejected():
	with pytest.raises(ValueError):
		parse_player_hits({"result": [{"id": "alice"}]})
	with pytest.raises(ValueError):
		parse_player_hits([])
	with pytest.raises(ValueError):
		parse_player_profile({"username": "Alice"})
	assert parse_player_profile({"id": "Bob", "username": "Bob"}) == PlayerProfile(
		"bob", "Bob", url="https://lichess.org/@/Bob",
	)
