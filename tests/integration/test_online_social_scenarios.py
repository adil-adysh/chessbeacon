"""Scenario-level checks for the online/social application components.

These use the production account, repository, controller, notification and
challenge adapters with deterministic network fakes. They intentionally avoid
live Lichess calls and real account mutations.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	AccountAuthStatus,
	AccountStateSnapshot,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.matchmaking import (
	PRESETS,
	config_from_preset,
	format_config_summary,
	validate_config,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.notifications import (
	NotificationKind,
	NotificationPreferences,
	NotificationPriority,
	priority_for,
	should_notify,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.application.social import (
	FriendsController,
)
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.lichess.challenges import LichessChallenges
from globalPlugins.accessibleLichess.accessible_lichess.lichess.relations import (
	FollowedPlayer,
	PlayerPresence,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.social_repository import SocialRepository
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import Capability, PolicyError

SCOPES = frozenset({
	"board:play", "challenge:read", "challenge:write", "study:read", "follow:read", "follow:write",
})


class FakeAccount:
	def __init__(self, account_id: str = "account-a") -> None:
		self.snapshot = AccountStateSnapshot(
			status=AccountAuthStatus.VERIFIED,
			account_id=account_id,
			username=account_id,
			granted_scopes=SCOPES,
			session_generation=1,
		)
		self.listeners = []

	def state(self):
		return self.snapshot

	@property
	def account_id(self):
		return self.snapshot.account_id

	def authenticated_client(self):
		return SimpleNamespace(token="test-token")

	def subscribe(self, listener):
		self.listeners.append(listener)
		return lambda: self.listeners.remove(listener)

	def switch(self, account_id: str, generation: int) -> None:
		self.snapshot = AccountStateSnapshot(
			status=AccountAuthStatus.VERIFIED,
			account_id=account_id,
			username=account_id,
			granted_scopes=SCOPES,
			session_generation=generation,
		)
		for listener in tuple(self.listeners):
			listener(self.snapshot)


class FakeSource:
	def __init__(self) -> None:
		self.following_gate = threading.Event()
		self.search_gate = threading.Event()
		self.following_data = (FollowedPlayer("alice", "Alice", "IM"),)
		self.presence_data = (PlayerPresence("alice", "Alice", True, False),)
		self.search_data = {"new": (), "old": ()}
		self.searches: list[str] = []

	async def following(self, *, priority=None):
		await asyncio.to_thread(self.following_gate.wait)
		return self.following_data

	async def presence(self, usernames, *, priority=None):
		return self.presence_data

	async def search(self, term, *, priority=None):
		self.searches.append(term)
		if term == "old":
			await asyncio.to_thread(self.search_gate.wait)
		return self.search_data.get(term, ())

	async def profile(self, username, *, priority=None):
		raise AssertionError("profile is not used in these scenarios")

	async def follow(self, username):
		pass

	async def unfollow(self, username):
		pass


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconScenarioRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def _repository(runtime, account, source):
	return SocialRepository(
		account,
		None,
		None,
		runtime=runtime,
		async_client_factory=lambda _token, _account_id: source,
	)


def _wait_until(predicate, timeout: float = 2.0) -> None:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return
		time.sleep(0.005)
	raise AssertionError("condition was not met before the timeout")


def test_delayed_account_a_following_never_appears_for_account_b(runtime):
	account, source = FakeAccount("account-a"), FakeSource()
	service = _repository(runtime, account, source)
	service.refresh(force=True)
	_wait_until(lambda: source.following_gate is not None)
	account.switch("account-b", generation=2)
	_wait_until(lambda: service.snapshot().account_id == "account-b")
	source.following_gate.set()
	time.sleep(0.05)
	assert service.snapshot().account_id == "account-b"
	assert service.snapshot().players == ()
	assert service.snapshot().has_value is False
	service.close()


def test_later_search_term_wins_even_when_the_older_response_is_slow(runtime):
	account, source = FakeAccount(), FakeSource()
	service = _repository(runtime, account, source)
	controller = FriendsController(account, service)
	outcomes = []
	service.search("old", outcomes.append)
	service.search("new", outcomes.append)
	_wait_until(lambda: any(outcome.term == "new" for outcome in outcomes))
	source.search_gate.set()
	_wait_until(lambda: any(outcome.term == "old" for outcome in outcomes))
	assert any(outcome.term == "old" and outcome.superseded for outcome in outcomes)
	assert controller.state().search_term == ""
	controller.close()
	service.close()


def test_active_competitive_game_blocks_engine_and_presence_noise():
	policy = ChessController()
	policy.register_active_competitive_game("rated-game")
	assert policy.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False
	with pytest.raises(PolicyError) as denial:
		policy.require_capability(Capability.ENGINE_RECOMMENDATIONS)
	assert "competitive" in str(denial.value).casefold()
	preferences = NotificationPreferences(friend_online=True)
	assert not should_notify(
		preferences, NotificationKind.FRIEND_ONLINE, game_active=True, initial_sync=False,
	)
	assert priority_for(NotificationKind.GAME_START) is NotificationPriority.CRITICAL


def test_preset_configuration_maps_to_the_documented_seek_form():
	rapid = config_from_preset(next(preset for preset in PRESETS if preset.key == "rapid-10-5"), rated=True)
	validate_config(rapid)
	assert format_config_summary(rapid) == (
		"Standard chess. Rated. Ten minutes plus five seconds. Random color."
	)

	class Api:
		def __init__(self):
			self.calls = []

		def open_stream(self, path, *, method="GET", form=None, read_timeout=None):
			self.calls.append((method, path, form))
			return "stream"

	api = Api()
	assert LichessChallenges(api).seek(
		minutes=rapid.minutes, increment_seconds=rapid.increment, rated=rapid.rated, color=rapid.color,
	) == "stream"
	assert api.calls == [("POST", "/api/board/seek", {
		"time": "10", "increment": "5", "rated": "true", "variant": "standard",
	})]

	blitz_preset = next(preset for preset in PRESETS if preset.key == "blitz-5-3")
	blitz = config_from_preset(blitz_preset, rated=True)
	with pytest.raises(ValueError, match="rapid or classical"):
		validate_config(blitz)
	assert blitz_preset.support.value == "lobbyOnly"
