"""Repeated repository synchronization must return the runtime to a quiet state.

Each cycle submits a refresh, waits for the runtime to go idle, and checks the
publication. The point is not one refresh working: it is that task counts,
thread counts and the bounded submission history do not grow across cycles.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	AccountAuthStatus,
	AccountStateSnapshot,
	SynchronizationState,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.challenges import ChallengeLists
from globalPlugins.accessibleLichess.accessible_lichess.lichess.repositories import ChallengesRepository

_CYCLES = 25
_HISTORY_LIMIT = 128


class FakeAccountService:
	def state(self):
		return AccountStateSnapshot(
			status=AccountAuthStatus.VERIFIED,
			account_id="me",
			username="me",
			session_generation=1,
		)

	@property
	def account_id(self):
		return "me"

	def authenticated_client(self):
		return SimpleNamespace(token="test-token")

	def subscribe(self, listener):
		return lambda: None

	def subscribe_events(self, listener):
		return lambda: None


class CountingApi:
	def __init__(self) -> None:
		self.calls = 0

	async def list_challenges(self, *, force_refresh: bool = False) -> ChallengeLists:
		self.calls += 1
		await asyncio.sleep(0.001)
		return ChallengeLists((), ())


def test_repeated_refreshes_return_the_runtime_to_idle():
	runtime = ApplicationRuntime(name="ChessBeaconRepositoryStabilityRuntime")
	runtime.start()
	threads_before = threading.active_count()
	api = CountingApi()
	repository = ChallengesRepository(
		FakeAccountService(),
		None,
		executor=lambda work, name: pytest.fail("the executor path must not run"),
		dispatch=None,
		wall_clock=lambda: 0.0,
		runtime=runtime,
		async_api_factory=lambda token, account_id: api,
	)
	try:
		for _ in range(_CYCLES):
			repository.refresh(force=True)
			assert runtime.wait_for_idle(5.0)
			snapshot = repository.snapshot()
			assert snapshot.synchronization_state is SynchronizationState.FRESH
			assert snapshot.refresh_in_progress is False
			assert snapshot.last_error is None
			assert runtime.active_count() == 0
		assert api.calls == _CYCLES
		assert threading.active_count() <= threads_before
		assert len(runtime.finished_snapshot()) <= _HISTORY_LIMIT
	finally:
		repository.close()
		report = runtime.shutdown(2.0)
	assert report.clean is True, report.summary()
	assert report.survivors == ()
