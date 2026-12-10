from __future__ import annotations

import asyncio

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.challenges import (
	AsyncLichessChallenges,
	ChallengeLists,
	LichessChallenges,
)


class FakeAPI:
	def __init__(self):
		self.calls = []

	def get_json(self, path):
		self.calls.append(("GET", path, None))
		return {
			"in": [{"id": "incoming-1", "status": "created", "challenger": {"name": "Opponent"}}],
			"out": [{"id": "outgoing-1", "status": "created", "destUser": {"name": "Friend"}}],
		}

	def post(self, path):
		self.calls.append(("POST", path, None))
		return b""

	def post_form(self, path, values):
		self.calls.append(("POST", path, values))
		return b"{}"

	def open_stream(self, path, *, method="GET", form=None):
		self.calls.append((method, path, form))
		return "challenge-stream"


def test_challenge_list_validates_ids_and_separates_incoming_from_outgoing() -> None:
	challenges = LichessChallenges(FakeAPI())
	result = challenges.list_challenges()
	assert isinstance(result, ChallengeLists)
	assert result.incoming[0].opponent == "Opponent"
	assert result.outgoing[0].opponent == "Friend"


def test_create_challenge_uses_supported_keepalive_form_and_action_endpoints() -> None:
	api = FakeAPI()
	challenges = LichessChallenges(api)
	stream = challenges.create("Friend Name", rated=False, initial_seconds=300, increment_seconds=2, color="white")
	assert stream == "challenge-stream"
	challenges.accept("incoming-1")
	challenges.decline("incoming-1", reason="later")
	challenges.cancel("outgoing-1")
	assert api.calls == [
		("POST", "/api/challenge/Friend%20Name", {
			"rated": "false", "clock.limit": "300", "clock.increment": "2",
			"color": "white", "variant": "standard", "keepAliveStream": "true",
		}),
		("POST", "/api/challenge/incoming-1/accept", None),
		("POST", "/api/challenge/incoming-1/decline", {"reason": "later"}),
		("POST", "/api/challenge/outgoing-1/cancel", None),
	]


def test_challenge_validation_rejects_unsupported_time_controls_and_reasons() -> None:
	challenges = LichessChallenges(FakeAPI())
	with pytest.raises(ValueError, match="time control"):
		challenges.create("friend", rated=True, initial_seconds=17, increment_seconds=0)
	with pytest.raises(ValueError, match="reason"):
		challenges.decline("challenge-1", reason="unsupported")


def test_challenge_list_cache_expires_and_successful_mutations_invalidate() -> None:
	class CountingAPI(FakeAPI):
		def get_json(self, path):
			self.calls.append(("GET", path, None))
			return {"in": [], "out": []}

	now = [0.0]
	api = CountingAPI()
	challenges = LichessChallenges(api, clock=lambda: now[0])
	assert challenges.list_challenges() == challenges.list_challenges()
	assert len(api.calls) == 1

	now[0] += 15
	challenges.list_challenges()
	assert len(api.calls) == 2
	challenges.accept("incoming-1")
	challenges.list_challenges()
	assert len(api.calls) == 4


class FakeAsyncAPI:
	def __init__(self, payload=None):
		self.calls = []
		self.payload = payload or {
			"in": [{"id": "incoming-1", "status": "created", "challenger": {"name": "Opponent"}}],
			"out": [],
		}

	async def get_json(self, path):
		self.calls.append(path)
		return self.payload


class RecordingAsyncGateway:
	def __init__(self):
		self.identities = []

	async def execute(self, identity, work, *, priority=None):
		self.identities.append(identity)
		return await work()


def test_async_challenge_list_parses_schedules_and_reuses_the_cache() -> None:
	api = FakeAsyncAPI()
	gateway = RecordingAsyncGateway()
	challenges = AsyncLichessChallenges(api, account_id="me", gateway=gateway)

	result = asyncio.run(challenges.list_challenges())
	assert isinstance(result, ChallengeLists)
	assert result.incoming[0].id == "incoming-1"
	assert gateway.identities[0].endpoint == "/api/challenge"
	assert gateway.identities[0].account_partition == "me"

	again = asyncio.run(challenges.list_challenges())
	assert again is result
	assert len(api.calls) == 1
	assert len(gateway.identities) == 1
