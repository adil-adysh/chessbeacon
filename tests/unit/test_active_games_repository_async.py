"""The active-games repository refresh as a runtime task.

This repository is the authoritative reconciliation read for fair play, so the
tests assert both the coroutine execution and the policy transitions: an
authoritative success reconciles the protected active-game set, and a failure
marks account activity unknown and persists the marker.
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
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessConnectionError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.games import OngoingGame
from globalPlugins.accessibleLichess.accessible_lichess.lichess.repositories import (
	ActiveGamesRepository,
)

_GAMES = (
	OngoingGame("g1", "white", True, True, "standard", "Opponent", "fen-1"),
	OngoingGame("g2", "black", False, False, "standard", "Other", "fen-2"),
)


class FakePolicyService:
	def __init__(self) -> None:
		self.reconciled: list[tuple[str, ...]] = []
		self.unknown_marks = 0

	def reconcile_active_competitive_games(self, game_ids):
		self.reconciled.append(tuple(game_ids))

	def register_active_competitive_game(self, game_id):
		self.registered = getattr(self, "registered", set()) | {game_id}

	def remove_active_competitive_game(self, game_id):
		self.registered = getattr(self, "registered", set()) - {game_id}

	def mark_account_activity_unknown(self) -> None:
		self.unknown_marks += 1


class FakeAccountService:
	def __init__(self, *, account_id: str | None = "me", session_generation: int = 1) -> None:
		self._snapshot = AccountStateSnapshot(
			status=AccountAuthStatus.VERIFIED if account_id else AccountAuthStatus.SIGNED_OUT,
			account_id=account_id,
			username=account_id,
			session_generation=session_generation,
		)
		self.policy_service = FakePolicyService()
		self.marker_writes = 0
		self._token = "test-token"

	def state(self) -> AccountStateSnapshot:
		return self._snapshot

	@property
	def account_id(self) -> str | None:
		return self._snapshot.account_id

	def authenticated_client(self):
		return SimpleNamespace(token=self._token)

	def persist_policy_marker(self) -> bool:
		self.marker_writes += 1
		return True

	async def persist_policy_marker_async(self) -> bool:
		return self.persist_policy_marker()

	def subscribe(self, listener):
		return lambda: None

	def subscribe_events(self, listener):
		return lambda: None


class FakeAsyncGames:
	def __init__(self, *, hold: threading.Event | None = None, error: Exception | None = None) -> None:
		self.hold = hold
		self.error = error
		self.calls = 0
		self.entered = threading.Event()

	async def list_ongoing(self, *, limit: int = 10, priority=None):
		self.calls += 1
		self.entered.set()
		if self.hold is not None:
			while not self.hold.is_set():
				await asyncio.sleep(0.005)
		if self.error is not None:
			raise self.error
		return _GAMES


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconActiveGamesRepositoryRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def _repository(runtime, account, factory):
	def executor(work, name):
		raise AssertionError("the thread executor must not run when a runtime is available")

	return ActiveGamesRepository(
		account,
		None,
		executor=executor,
		dispatch=None,
		wall_clock=lambda: 100.0,
		runtime=runtime,
		async_api_factory=factory,
	)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.01)
	return False


def test_an_authoritative_refresh_publishes_games_and_reconciles_policy(runtime):
	account = FakeAccountService()
	api = FakeAsyncGames()
	repository = _repository(runtime, account, lambda token, account_id: api)

	repository.refresh(force=True)
	assert _wait_for(lambda: repository.snapshot().has_value and account.marker_writes == 1)
	snapshot = repository.snapshot()
	assert snapshot.synchronization_state is SynchronizationState.FRESH
	assert [game.game_id for game in snapshot.items] == ["g1", "g2"]
	assert account.policy_service.reconciled == [("g1", "g2")]


def test_owned_game_remains_in_policy_until_terminal_snapshot(runtime):
	account = FakeAccountService()
	repository = _repository(runtime, account, lambda *_: FakeAsyncGames())
	try:
		repository.protect_game_until_finished("game-1")
		repository.refresh(force=True)
		assert _wait_for(lambda: bool(account.policy_service.reconciled))
		assert account.policy_service.registered == {"game-1"}
		assert account.policy_service.reconciled[-1] == ("g1", "g2", "game-1")
		repository.release_protected_game("game-1")
		assert account.policy_service.registered == set()
	finally:
		repository.close()


def test_explicitly_not_reconciling_leaves_policy_and_marker_untouched(runtime):
	account = FakeAccountService()
	api = FakeAsyncGames()
	repository = _repository(runtime, account, lambda token, account_id: api)

	repository.refresh(force=True, reconcile_policy=False)
	assert _wait_for(lambda: repository.snapshot().has_value)
	assert repository.snapshot().synchronization_state is SynchronizationState.FRESH
	assert account.policy_service.reconciled == []
	assert account.marker_writes == 0
	repository.close()


def test_a_failed_refresh_marks_activity_unknown_and_keeps_the_rows(runtime):
	account = FakeAccountService()
	api = FakeAsyncGames()
	repository = _repository(runtime, account, lambda token, account_id: api)
	repository.refresh(force=True)
	assert _wait_for(lambda: repository.snapshot().has_value)

	api.error = LichessConnectionError("Lichess is unreachable")
	repository.refresh(force=True)
	assert _wait_for(lambda: account.policy_service.unknown_marks == 1)
	assert _wait_for(lambda: repository.snapshot().last_error is not None)
	snapshot = repository.snapshot()
	assert snapshot.has_value is True
	assert [game.game_id for game in snapshot.items] == ["g1", "g2"]
	assert snapshot.synchronization_state in {
		SynchronizationState.STALE,
		SynchronizationState.OFFLINE,
	}
	assert account.marker_writes >= 1
	repository.close()


def test_a_superseded_refresh_cannot_publish_its_result(runtime):
	hold = threading.Event()
	account = FakeAccountService()
	api = FakeAsyncGames(hold=hold)
	repository = _repository(runtime, account, lambda token, account_id: api)

	repository.refresh(force=True)
	assert api.entered.wait(5.0)
	repository.invalidate()
	hold.set()
	assert _wait_for(lambda: repository._refresh_in_flight is False)
	assert repository.snapshot().synchronization_state is not SynchronizationState.FRESH
	assert account.policy_service.reconciled == []
	repository.close()


def test_close_cancels_an_in_flight_refresh_and_clears_the_flag(runtime):
	hold = threading.Event()
	account = FakeAccountService()
	api = FakeAsyncGames(hold=hold)
	repository = _repository(runtime, account, lambda token, account_id: api)
	repository.refresh(force=True)
	assert api.entered.wait(5.0)
	assert repository.snapshot().refresh_in_progress is True

	repository.close()
	assert _wait_for(lambda: repository._refresh_in_flight is False)
	assert repository.snapshot().refresh_in_progress is False
	assert account.policy_service.reconciled == []
	hold.set()


def test_a_repository_without_a_runtime_keeps_the_thread_path():
	account = FakeAccountService()
	calls: list[str] = []

	def executor(work, name):
		calls.append(name)
		work()

	repository = ActiveGamesRepository(
		account,
		None,
		executor=executor,
		dispatch=None,
		wall_clock=lambda: 100.0,
	)
	account.authenticated_client = lambda: _SyncGamesClient()  # type: ignore[method-assign]
	repository.refresh(force=True)
	assert calls == ["ChessBeaconActiveGamesSync"]
	assert repository.snapshot().synchronization_state is SynchronizationState.FRESH
	assert account.policy_service.reconciled == [("g1",)]
	repository.close()


class _SyncGamesClient:
	token = "test-token"

	def get_json(self, path):
		return {
			"nowPlaying": [
				{
					"gameId": "g1",
					"color": "white",
					"isMyTurn": True,
					"rated": True,
					"variant": {"key": "standard"},
					"opponent": {"username": "Opponent"},
					"fen": "fen-1",
				}
			]
		}
