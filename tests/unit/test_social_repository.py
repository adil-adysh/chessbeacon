"""Social repository behavior under the real application runtime.

The runtime is real because that is the boundary the product uses; the account,
the store and the social source are deterministic fakes.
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
	SynchronizationState,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.application.social import (
	FriendsController,
	PlayerProfile,
	SocialFilter,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.persistent_store import PersistentLichessStore
from globalPlugins.accessibleLichess.accessible_lichess.lichess.relations import (
	FollowedPlayer,
	PlayerPresence,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.social_repository import SocialRepository

SCOPES = frozenset({"board:play", "challenge:read", "challenge:write", "study:read", "follow:read", "follow:write"})


class FakeAccount:
	def __init__(self, *, account_id: str | None = "me", scopes: frozenset[str] = SCOPES,
			status: AccountAuthStatus = AccountAuthStatus.VERIFIED, session_generation: int = 1) -> None:
		self.snapshot = AccountStateSnapshot(
			status=status, account_id=account_id, username=account_id,
			granted_scopes=scopes, session_generation=session_generation,
		)
		self.listeners = []
		self.token = "test-token"

	def state(self):
		return self.snapshot

	@property
	def account_id(self):
		return self.snapshot.account_id

	def authenticated_client(self):
		return SimpleNamespace(token=self.token)

	def subscribe(self, listener):
		self.listeners.append(listener)
		return lambda: self.listeners.remove(listener)

	def switch(self, snapshot: AccountStateSnapshot) -> None:
		self.snapshot = snapshot
		for listener in tuple(self.listeners):
			listener(snapshot)


class FakeSource:
	def __init__(self) -> None:
		self.following_data = (
			FollowedPlayer("alice", "Alice", "IM"),
			FollowedPlayer("bob", "Bob"),
		)
		self.presence_data = (
			PlayerPresence("alice", "Alice", True, True, "game1234"),
			PlayerPresence("bob", "Bob", False, False),
		)
		self.following_error = None
		self.presence_error = None
		self.search_results = {"alice": (), "bobby": ()}
		self.search_calls = []
		self.follow_calls = []
		self.profile_result = PlayerProfile("alice", "Alice", "IM", online=True)
		self.search_gate: threading.Event | None = None

	async def following(self, *, priority=None):
		if self.following_error is not None:
			raise self.following_error
		return self.following_data

	async def presence(self, usernames, *, priority=None):
		if self.presence_error is not None:
			raise self.presence_error
		return self.presence_data

	async def search(self, term, *, priority=None):
		self.search_calls.append(term)
		gate = self.search_gate
		while gate is not None and not gate.is_set():
			await asyncio.sleep(0.005)
		return tuple(self.search_results.get(term, ()))

	async def profile(self, username, *, priority=None):
		return self.profile_result

	async def follow(self, username):
		self.follow_calls.append(("follow", username))

	async def unfollow(self, username):
		self.follow_calls.append(("unfollow", username))


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconSocialRepositoryRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


@pytest.fixture
def store():
	instance = PersistentLichessStore(":memory:")
	try:
		yield instance
	finally:
		instance.close()


def _repository(runtime, account, store, source):
	return SocialRepository(
		account,
		store,
		gateway=None,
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


def test_refresh_merges_presence_and_persists_following(runtime, store):
	account, source = FakeAccount(), FakeSource()
	service = _repository(runtime, account, store, source)
	service.refresh(force=True)
	_wait_until(lambda: service.snapshot().has_value and service.snapshot().state is SynchronizationState.FRESH)
	snapshot = service.snapshot()
	assert [player.username for player in snapshot.players] == ["Alice", "Bob"]
	assert snapshot.players[0].online is True
	assert snapshot.players[0].game_id == "game1234"
	assert snapshot.players[1].online is False
	assert snapshot.presence_fetched_at is not None
	assert snapshot.online_count == 1
	record = store.get_dataset(namespace="social", dataset_key="me:following")
	assert record is not None
	assert [row["username"] for row in record.payload["players"]] == ["Alice", "Bob"]
	service.close()


def test_missing_follow_scope_never_calls_the_network(runtime, store):
	account = FakeAccount(scopes=frozenset({"board:play"}))
	source = FakeSource()
	service = _repository(runtime, account, store, source)
	service.refresh(force=True)
	_wait_until(lambda: service.snapshot().authorization_required)
	assert service.snapshot().state is SynchronizationState.AUTHORIZATION_REQUIRED
	assert source.search_calls == []
	service.close()


def test_presence_failure_keeps_previous_confirmed_flags(runtime, store):
	account, source = FakeAccount(), FakeSource()
	service = _repository(runtime, account, store, source)
	service.refresh(force=True)
	_wait_until(lambda: service.snapshot().has_value)
	source.presence_error = OSError("network down")
	service.refresh_presence(force=True)
	_wait_until(lambda: service.snapshot().last_error is not None)
	assert service.snapshot().players[0].online is True
	service.close()


def test_later_search_supersedes_an_in_flight_term(runtime, store):
	account, source = FakeAccount(), FakeSource()
	service = _repository(runtime, account, store, source)
	gate = threading.Event()
	source.search_gate = gate
	outcomes = []
	service.search("alice", outcomes.append)
	_deadline = time.monotonic() + 2.0
	while not source.search_calls and time.monotonic() < _deadline:
		time.sleep(0.005)
	source.search_gate = None
	service.search("bobby", outcomes.append)
	_wait_until(lambda: any(outcome.term == "bobby" and not outcome.error for outcome in outcomes))
	gate.set()
	_wait_until(lambda: any(outcome.term == "alice" and outcome.superseded for outcome in outcomes))
	assert any(outcome.term == "bobby" and not outcome.error for outcome in outcomes)
	service.close()


def test_follow_mutation_reports_and_refreshes(runtime, store):
	account, source = FakeAccount(), FakeSource()
	service = _repository(runtime, account, store, source)
	service.refresh(force=True)
	_wait_until(lambda: service.snapshot().has_value)
	results = []
	service.follow("Alice", on_complete=results.append)
	_wait_until(lambda: results)
	assert results == [None]
	assert source.follow_calls == [("follow", "Alice")]
	service.close()


def test_cached_following_restores_as_stale(runtime, store):
	account, source = FakeAccount(), FakeSource()
	first = _repository(runtime, account, store, source)
	first.refresh(force=True)
	_wait_until(lambda: first.snapshot().has_value)
	first.close()
	second = _repository(runtime, FakeAccount(), store, source)
	asyncio.run(second.restore_from_store_async())
	snapshot = second.snapshot()
	assert snapshot.has_value
	assert snapshot.state is SynchronizationState.STALE
	assert [player.username for player in snapshot.players] == ["Alice", "Bob"]
	assert snapshot.players[0].online is None
	second.close()


def test_account_switch_clears_previous_account_players(runtime, store):
	account, source = FakeAccount(), FakeSource()
	service = _repository(runtime, account, store, source)
	service.refresh(force=True)
	_wait_until(lambda: service.snapshot().has_value)
	account.switch(AccountStateSnapshot(
		status=AccountAuthStatus.VERIFIED, account_id="other", username="other",
		granted_scopes=SCOPES, session_generation=2,
	))
	_wait_until(lambda: service.snapshot().account_id == "other")
	assert service.snapshot().players == ()
	assert service.snapshot().has_value is False
	service.close()


def test_controller_filters_selection_and_presence(runtime, store):
	account, source = FakeAccount(), FakeSource()
	service = _repository(runtime, account, store, source)
	controller = FriendsController(account, service)
	controller.activate()
	_wait_until(lambda: controller.state().data.has_value)
	state = controller.state()
	assert [player.username for player in state.visible_players] == ["Alice", "Bob"]
	assert state.selected_id == "alice"
	controller.set_filter(SocialFilter.PLAYING)
	assert [player.username for player in controller.state().visible_players] == ["Alice"]
	controller.set_query("bob")
	assert controller.state().visible_players == ()
	assert controller.state().selected_id is None
	controller.close()
	service.close()

def test_controller_reveals_authorization_for_an_older_token(runtime, store):
	account = FakeAccount(scopes=frozenset({"board:play"}))
	service = _repository(runtime, account, store, FakeSource())
	controller = FriendsController(account, service)
	controller.activate()
	_wait_until(lambda: controller.state().authorization_required)
	assert controller.state().data.state is SynchronizationState.AUTHORIZATION_REQUIRED
	controller.close()
	service.close()
