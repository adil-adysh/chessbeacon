"""Saved-account restoration as a runtime task.

The restore path is the startup-critical one: it decides whether the user is
signed in. The test drives the real account service with a fake credential store
and a fake coroutine validator, so the state transitions, the off-loop
completion and the cancellation behaviour are the product's.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	AccountAuthStatus,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.account_service import LichessAccountService
from globalPlugins.accessibleLichess.accessible_lichess.lichess.auth import (
	LichessAccount,
	LichessOAuth,
	OAuthRevokedError,
	OAuthTransientError,
	ValidatedAccount,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.gateway import LichessApiGateway
from globalPlugins.accessibleLichess.accessible_lichess.lichess.persistent_store import (
	PersistentLichessStore,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse

_ACCOUNT = ValidatedAccount(LichessAccount("acc-1", "PlayerOne"), frozenset({"board:play"}))


def _transport(url: str, timeout: float, headers: dict, method: str = "GET", body: bytes | None = None):
	if url.endswith("/api/token/test"):
		token = (body or b"").decode("utf-8")
		return HTTPResponse(
			200,
			{},
			(
				f'{{"{token}":{{"userId":"acc-1","scopes":"board:play,challenge:read,challenge:write,study:read"}}}}'
			).encode(),
		)
	if url.endswith("/api/account"):
		return HTTPResponse(200, {}, b'{"id":"acc-1","username":"PlayerOne"}')
	return HTTPResponse(404, {}, b"")


class MemoryCredentials:
	def __init__(self, initial: str | None = "saved-tok") -> None:
		self.value = initial

	def load(self) -> str | None:
		return self.value

	def save(self, token: str) -> None:
		self.value = token

	def clear(self) -> None:
		self.value = None


class FakeAccountEvents:
	def __init__(self, *_args, **_kwargs) -> None:
		self.closed = False

	def start(self) -> None:
		pass

	def close(self) -> None:
		self.closed = True


class FakeAsyncValidation:
	def __init__(
		self,
		*,
		result: ValidatedAccount | None = _ACCOUNT,
		hold: threading.Event | None = None,
		error: Exception | None = None,
	) -> None:
		self.result = result
		self.hold = hold
		self.error = error
		self.calls = 0
		self.entered = threading.Event()

	async def validate_saved_account(self, *, priority=None) -> ValidatedAccount | None:
		self.calls += 1
		self.entered.set()
		if self.hold is not None:
			while not self.hold.is_set():
				await asyncio.sleep(0.005)
		if self.error is not None:
			raise self.error
		return self.result


@pytest.fixture
def store():
	instance = PersistentLichessStore(":memory:")
	try:
		yield instance
	finally:
		instance.close()


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconAccountRestoreRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def _service(runtime, store, validation, *, executor=None):
	def fail_executor(work, name):
		raise AssertionError("the thread executor must not run when a runtime is available")

	return LichessAccountService(
		oauth=LichessOAuth("chessbeacon-nvda", MemoryCredentials(), transport=_transport),
		gateway=LichessApiGateway(transport=_transport),
		store=store,
		active_game_guard=MemoryCredentials(None),
		account_events_factory=lambda *args, **kwargs: FakeAccountEvents(),
		executor=executor or fail_executor,
		dispatch=None,
		wall_clock=lambda: 100.0,
		runtime=runtime,
		async_validation_factory=lambda oauth: validation,
	)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.01)
	return False


def test_restore_runs_as_a_runtime_task_and_commits_the_account(runtime, store):
	validation = FakeAsyncValidation()
	service = _service(runtime, store, validation)

	service.restore_saved_account_async()

	assert _wait_for(lambda: service.state().status is AccountAuthStatus.VERIFIED)
	assert validation.calls == 1
	assert service.state().username == "PlayerOne"
	assert service.state().account_id == "acc-1"
	assert "board:play" in service.state().granted_scopes
	service.close()


def test_a_transient_failure_keeps_the_cached_identity(runtime, store):
	store.save_account_profile(
		account_id="acc-1",
		username="PlayerOne",
		granted_scopes=("board:play", "study:read"),
		last_verified_at=10.0,
	)
	validation = FakeAsyncValidation(error=OAuthTransientError("Lichess is unreachable"))
	service = _service(runtime, store, validation)

	service.restore_saved_account_async()

	assert _wait_for(lambda: service.state().status is AccountAuthStatus.TEMPORARILY_UNAVAILABLE)
	# Offline viewing keeps the cached identity and the saved credential.
	assert service.state().username == "PlayerOne"
	assert service.state().account_id == "acc-1"
	service.close()


def test_a_revoked_token_is_reported(runtime, store):
	validation = FakeAsyncValidation(error=OAuthRevokedError("Lichess rejected the saved access token"))
	service = _service(runtime, store, validation)

	service.restore_saved_account_async()

	assert _wait_for(lambda: service.state().status is AccountAuthStatus.REVOKED_OR_INVALID)
	assert service.state().account_id is None
	service.close()


def test_close_cancels_an_in_flight_restore(runtime, store):
	hold = threading.Event()
	validation = FakeAsyncValidation(hold=hold)
	service = _service(runtime, store, validation)

	service.restore_saved_account_async()
	assert validation.entered.wait(5.0)
	service.close()
	hold.set()

	assert _wait_for(lambda: service._restore_in_flight is False)
	# A cancelled restore must not fabricate a signed-in account.
	assert service.state().status is not AccountAuthStatus.VERIFIED


def test_a_service_without_a_runtime_keeps_the_executor_path(store):
	calls: list[str] = []

	def executor(work, name):
		calls.append(name)
		work()

	service = LichessAccountService(
		oauth=LichessOAuth("chessbeacon-nvda", MemoryCredentials(), transport=_transport),
		gateway=LichessApiGateway(transport=_transport),
		store=store,
		active_game_guard=MemoryCredentials(None),
		account_events_factory=lambda *args, **kwargs: FakeAccountEvents(),
		executor=executor,
		dispatch=None,
		wall_clock=lambda: 100.0,
	)

	service.restore_saved_account_async()

	assert calls == ["ChessBeaconAccountRestore"]
	assert service.state().status is AccountAuthStatus.VERIFIED
	service.close()
