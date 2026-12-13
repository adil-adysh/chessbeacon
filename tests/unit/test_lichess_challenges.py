from __future__ import annotations

import asyncio

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.challenges import (
	AsyncLichessChallenges,
	ChallengeLists,
	LichessChallenges,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.online_controls import (
	ChallengeFilter,
	format_challenge_row,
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

	def open_stream(self, path, *, method="GET", form=None, read_timeout=None):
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


def test_public_seek_uses_standard_realtime_form_and_returns_owned_stream() -> None:
	api = FakeAPI()
	stream = LichessChallenges(api).seek(
		minutes=10, increment_seconds=3, rated=False, color="black", rating_range=(1200, 1800)
	)
	assert stream == "challenge-stream"
	assert api.calls == [
		("POST", "/api/board/seek", {
			"time": "10", "increment": "3", "rated": "false", "variant": "standard",
			"color": "black", "ratingRange": "1200-1800",
		})
	]
	with pytest.raises(ValueError, match="rapid or classical"):
		LichessChallenges(api).seek(minutes=5, increment_seconds=3, rated=False)
	assert len(api.calls) == 1


def test_challenge_summary_retains_clock_variant_and_opponent_rating() -> None:
	api = FakeAPI()
	api.get_json = lambda path: {
		"in": [{
			"id": "in1", "status": "created", "rated": True,
			"challenger": {"name": "Opponent", "rating": 1642},
			"variant": {"key": "standard"}, "speed": "blitz",
			"timeControl": {"type": "clock", "limit": 330, "increment": 2},
		}],
		"out": [],
	}
	item = LichessChallenges(api).list_challenges().incoming[0]
	assert (item.variant, item.initial_seconds, item.increment_seconds, item.opponent_rating) == (
		"standard", 330, 2, 1642
	)
	assert format_challenge_row(item, "Incoming") == (
		"Incoming: Opponent, rating 1642, Blitz, 5:30 plus 2 seconds, Standard, rated"
	)
	assert ChallengeFilter("opponent", 1600, 1700, "blitz", True).matches(item)
	assert not ChallengeFilter(game_format="rapid").matches(item)
	assert not ChallengeFilter(maximum_rating=1600).matches(item)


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

def test_correspondence_seek_uses_days_and_returns_the_seek_id() -> None:
	class Api(FakeAPI):
		def post_form(self, path, values):
			self.calls.append(("POST", path, values))
			return b'{"id":"seek1234"}'

	api = Api()
	assert LichessChallenges(api).seek_correspondence(days=3, rated=True, color="white") == "seek1234"
	assert api.calls == [
		("POST", "/api/board/seek", {"days": "3", "rated": "true", "variant": "standard", "color": "white"}),
	]
	with pytest.raises(ValueError, match="days"):
		LichessChallenges(api).seek_correspondence(days=4, rated=True)


def test_open_challenge_uses_documented_urls_and_rejects_bad_payloads() -> None:
	class Api(FakeAPI):
		def post_form(self, path, values):
			self.calls.append(("POST", path, values))
			return (
				b'{"id":"open1234","url":"https://lichess.org/game/open1234",'
				b'"urlWhite":"https://lichess.org/game/open1234?color=white",'
				b'"urlBlack":"https://lichess.org/game/open1234?color=black"}'
			)

	api = Api()
	challenge = LichessChallenges(api).create_open(
		rated=False, initial_seconds=600, increment_seconds=5, name="Friday blitz",
	)
	assert challenge.id == "open1234"
	assert challenge.white_url.endswith("color=white")
	assert api.calls == [("POST", "/api/challenge/open", {
		"rated": "false", "variant": "standard", "clock.limit": "600",
		"clock.increment": "5", "name": "Friday blitz",
	})]
	class Broken(FakeAPI):
		def post_form(self, path, values):
			return b'{"id":"open1234","url":"https://lichess.org/game/open1234"}'
	with pytest.raises(ValueError, match="shareable"):
		LichessChallenges(Broken()).create_open(rated=False, days=3)


def test_ai_challenge_uses_level_and_clock_and_returns_game_id() -> None:
	class Api(FakeAPI):
		def post_form(self, path, values):
			self.calls.append(("POST", path, values))
			return b'{"id":"ai123456"}'

	api = Api()
	assert LichessChallenges(api).create_ai(level=5, initial_seconds=300, increment_seconds=2) == "ai123456"
	assert api.calls == [("POST", "/api/challenge/ai", {
		"level": "5", "variant": "standard", "color": "random",
		"clock.limit": "300", "clock.increment": "2",
	})]
	with pytest.raises(ValueError, match="level"):
		LichessChallenges(api).create_ai(level=9, initial_seconds=300, increment_seconds=2)
	with pytest.raises(ValueError, match="correspondence"):
		LichessChallenges(api).create_ai(level=2, days=3, initial_seconds=300, increment_seconds=0)

def test_correspondence_challenge_uses_days_without_a_clock_or_keepalive() -> None:
	class Api(FakeAPI):
		def post_form(self, path, values):
			self.calls.append(("POST", path, values))
			return b'{"id":"corr1234","status":"created"}'

	api = Api()
	assert LichessChallenges(api).create_correspondence(
		"Friend", days=3, rated=False, color="white",
	) == "corr1234"
	assert api.calls == [("POST", "/api/challenge/Friend", {
		"days": "3", "rated": "false", "color": "white", "variant": "standard",
	})]
	with pytest.raises(ValueError, match="days"):
		LichessChallenges(api).create_correspondence("Friend", days=4, rated=False)

def test_challenge_row_includes_title_and_requested_color() -> None:
	api = FakeAPI()
	api.get_json = lambda path: {
		"in": [{
			"id": "in1", "status": "created", "rated": True, "color": "white",
			"challenger": {"name": "Opponent", "title": "IM", "rating": 1642},
			"variant": {"key": "standard"}, "speed": "rapid",
			"timeControl": {"type": "clock", "limit": 1200, "increment": 15},
		}],
		"out": [],
	}
	item = LichessChallenges(api).list_challenges().incoming[0]
	assert (item.opponent_title, item.color) == ("IM", "white")
	assert format_challenge_row(item, "Incoming") == (
		"Incoming: Opponent, IM, rating 1642, Rapid, 20 minutes plus 15 seconds, "
		"Standard, rated, you play white"
	)
