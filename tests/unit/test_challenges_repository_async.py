"""The challenges repository refresh as a runtime task.

The runtime is real because that is the boundary the product uses; the account
service and the challenge API are deterministic fakes, so the generation fence,
the pending-refresh hand-off and cancellation can be driven precisely.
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
from globalPlugins.accessibleLichess.accessible_lichess.lichess.challenges import (
	ChallengeLists,
	ChallengeSummary,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessConnectionError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.repositories import ChallengesRepository

_CHALLENGES = ChallengeLists(
	(ChallengeSummary("c1", "Opponent", "created", False),),
	(),
)


class FakeAccountService:
	def __init__(self, *, account_id: str | None = "me", session_generation: int = 1) -> None:
		self._snapshot = AccountStateSnapshot(
			status=AccountAuthStatus.VERIFIED if account_id else AccountAuthStatus.SIGNED_OUT,
			account_id=account_id,
			username=account_id,
			session_generation=session_generation,
		)
		self._token = "test-token"

	def state(self) -> AccountStateSnapshot:
		return self._snapshot

	@property
	def account_id(self) -> str | None:
		return self._snapshot.account_id

	def authenticated_client(self):
		return SimpleNamespace(token=self._token)

	def subscribe(self, listener):
		return lambda: None

	def subscribe_events(self, listener):
		return lambda: None


class FakeAsyncChallenges:
	def __init__(self, *, hold: threading.Event | None = None, error: Exception | None = None) -> None:
		self.hold = hold
		self.error = error
		self.calls = 0
		self.entered = threading.Event()

	async def list_challenges(self, *, force_refresh: bool = False) -> ChallengeLists:
		self.calls += 1
		self.entered.set()
		if self.hold is not None:
			while not self.hold.is_set():
				await asyncio.sleep(0.005)
		if self.error is not None:
			raise self.error
		return _CHALLENGES


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconChallengesRepositoryRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def _repository(runtime, account, factory):
	def executor(work, name):
		raise AssertionError("the thread executor must not run when a runtime is available")

	return ChallengesRepository(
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


def test_refresh_publishes_a_fresh_snapshot_from_a_runtime_task(runtime):
	api = FakeAsyncChallenges()
	seen: list[tuple[str, str]] = []
	repository = _repository(
		runtime,
		FakeAccountService(),
		lambda token, account_id: (seen.append((token, account_id)) or api),
	)

	repository.refresh(force=True)
	assert _wait_for(
		lambda: repository.snapshot().synchronization_state is SynchronizationState.FRESH
	)
	snapshot = repository.snapshot()
	assert snapshot.has_value is True
	assert snapshot.items.incoming[0].id == "c1"
	assert snapshot.source == "network"
	assert snapshot.refresh_in_progress is False
	assert api.calls == 1
	assert seen == [("test-token", "me")]
	repository.close()


def test_a_forced_refresh_while_in_flight_runs_again(runtime):
	hold = threading.Event()
	api = FakeAsyncChallenges(hold=hold)
	repository = _repository(runtime, FakeAccountService(), lambda token, account_id: api)

	repository.refresh(force=True)
	assert api.entered.wait(5.0)
	# A second forced refresh is remembered, not dropped.
	repository.refresh(force=True)
	hold.set()
	assert _wait_for(lambda: api.calls == 2 and repository.snapshot().has_value)
	assert repository.snapshot().synchronization_state is SynchronizationState.FRESH
	repository.close()


def test_a_superseded_refresh_cannot_publish_its_result(runtime):
	hold = threading.Event()
	api = FakeAsyncChallenges(hold=hold)
	repository = _repository(runtime, FakeAccountService(), lambda token, account_id: api)

	repository.refresh(force=True)
	assert api.entered.wait(5.0)
	repository.invalidate()
	hold.set()
	assert _wait_for(lambda: repository._refresh_in_flight is False)
	assert repository.snapshot().synchronization_state is not SynchronizationState.FRESH
	assert repository.snapshot().has_value is False
	repository.close()


def test_a_failed_refresh_keeps_the_previous_rows_and_records_the_error(runtime):
	api = FakeAsyncChallenges()
	repository = _repository(runtime, FakeAccountService(), lambda token, account_id: api)
	repository.refresh(force=True)
	assert _wait_for(lambda: repository.snapshot().has_value)
	assert repository.snapshot().synchronization_state is SynchronizationState.FRESH

	api.error = LichessConnectionError("Lichess is unreachable")
	repository.refresh(force=True)
	assert _wait_for(lambda: repository.snapshot().last_error is not None)
	snapshot = repository.snapshot()
	assert snapshot.has_value is True
	assert snapshot.items.incoming[0].id == "c1"
	assert snapshot.synchronization_state in {
		SynchronizationState.STALE,
		SynchronizationState.OFFLINE,
	}
	assert snapshot.refresh_in_progress is False
	repository.close()


def test_close_cancels_an_in_flight_refresh_and_clears_the_flag(runtime):
	hold = threading.Event()
	api = FakeAsyncChallenges(hold=hold)
	repository = _repository(runtime, FakeAccountService(), lambda token, account_id: api)
	repository.refresh(force=True)
	assert api.entered.wait(5.0)
	assert repository.snapshot().refresh_in_progress is True

	repository.close()
	assert _wait_for(lambda: repository._refresh_in_flight is False)
	assert repository.snapshot().refresh_in_progress is False
	hold.set()


def test_a_repository_without_a_runtime_keeps_the_thread_path():
	account = FakeAccountService()
	calls: list[str] = []

	def executor(work, name):
		calls.append(name)
		work()

	repository = ChallengesRepository(
		account,
		None,
		executor=executor,
		dispatch=None,
		wall_clock=lambda: 100.0,
	)
	account.authenticated_client = lambda: _SyncChallengesClient()  # type: ignore[method-assign]
	repository.refresh(force=True)
	assert calls == ["ChessBeaconChallengesSync"]
	assert repository.snapshot().synchronization_state is SynchronizationState.FRESH
	repository.close()


class _SyncChallengesClient:
	token = "test-token"

	def get_json(self, path):
		return {
			"in": [{"id": "incoming-1", "status": "created", "challenger": {"name": "Opponent"}}],
			"out": [],
		}
