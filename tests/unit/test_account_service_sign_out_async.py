"""Signing out as a runtime task.

The account service owns generations, protected markers and state transitions, so
the test drives the real service with a fake credential store and a fake
coroutine logout. The point is the execution model: the revocation runs on the
loop, the completion off it, and closing the application cancels the work.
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
from globalPlugins.accessibleLichess.accessible_lichess.lichess.auth import LichessOAuth, OAuthRevokedError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.gateway import LichessApiGateway


class MemoryCredentials:
	def __init__(self, initial: str | None = "tok") -> None:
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


class FakeAsyncLogout:
	def __init__(self, *, hold: threading.Event | None = None, error: Exception | None = None) -> None:
		self.hold = hold
		self.error = error
		self.calls = 0
		self.entered = threading.Event()

	async def logout(self, *, priority=None) -> None:
		self.calls += 1
		self.entered.set()
		if self.hold is not None:
			while not self.hold.is_set():
				await asyncio.sleep(0.005)
		if self.error is not None:
			raise self.error


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconSignOutRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def _service(runtime, credentials, logout, *, executor=None, can_sign_out=None):
	def fail_executor(work, name):
		raise AssertionError("the thread executor must not run when a runtime is available")

	return LichessAccountService(
		oauth=LichessOAuth("chessbeacon-nvda", credentials, transport=_transport),
		gateway=LichessApiGateway(transport=_transport),
		account_events_factory=lambda *args, **kwargs: FakeAccountEvents(),
		executor=executor or fail_executor,
		dispatch=None,
		wall_clock=lambda: 100.0,
		can_sign_out_check=can_sign_out,
		runtime=runtime,
		async_logout_factory=lambda oauth: logout,
	)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.01)
	return False


def test_sign_out_runs_on_the_runtime_and_reports_completion(runtime):
	logout = FakeAsyncLogout()
	credentials = MemoryCredentials()
	service = _service(runtime, credentials, logout)
	completed: list[tuple[bool, str | None]] = []

	assert service.sign_out(on_complete=lambda ok, err: completed.append((ok, err))) is True
	assert _wait_for(lambda: completed)
	assert completed == [(True, None)]
	assert logout.calls == 1
	assert service.state().status is AccountAuthStatus.SIGNED_OUT
	assert service.state().message is None
	service.close()


def test_a_failed_revocation_still_signs_out_locally(runtime):
	logout = FakeAsyncLogout(error=OAuthRevokedError("Lichess did not revoke the token"))
	service = _service(runtime, MemoryCredentials(), logout)
	completed: list[tuple[bool, str | None]] = []

	service.sign_out(on_complete=lambda ok, err: completed.append((ok, err)))

	assert _wait_for(lambda: completed)
	ok, message = completed[0]
	assert ok is True
	assert message is not None and "did not confirm" not in message
	assert service.state().status is AccountAuthStatus.SIGNED_OUT
	# The message names the local-only outcome, as the thread path does.
	assert service.state().message is not None
	service.close()


def test_a_refused_sign_out_never_starts_a_task(runtime):
	logout = FakeAsyncLogout()
	service = _service(
		runtime,
		MemoryCredentials(),
		logout,
		can_sign_out=lambda: "Finish the active game first.",
	)
	completed: list[tuple[bool, str | None]] = []

	assert service.sign_out(on_complete=lambda ok, err: completed.append((ok, err))) is False
	assert completed == [(False, "Finish the active game first.")]
	assert logout.calls == 0
	service.close()


def test_close_cancels_an_in_flight_sign_out(runtime):
	hold = threading.Event()
	logout = FakeAsyncLogout(hold=hold)
	credentials = MemoryCredentials()
	service = _service(runtime, credentials, logout)

	service.sign_out()
	assert logout.entered.wait(5.0)
	service.close()
	hold.set()

	assert _wait_for(lambda: service._submission is None)
	# A cancelled sign-out must not leave a usable credential behind.
	assert _wait_for(lambda: credentials.value is None)


def test_a_service_without_a_runtime_keeps_the_executor_path():
	calls: list[str] = []
	credentials = MemoryCredentials()
	oauth = LichessOAuth("chessbeacon-nvda", credentials, transport=_transport)

	def executor(work, name):
		calls.append(name)
		work()

	service = LichessAccountService(
		oauth=oauth,
		gateway=LichessApiGateway(transport=_transport),
		account_events_factory=lambda *args, **kwargs: FakeAccountEvents(),
		executor=executor,
		dispatch=None,
		wall_clock=lambda: 100.0,
	)
	completed: list[tuple[bool, str | None]] = []

	service.sign_out(on_complete=lambda ok, err: completed.append((ok, err)))

	assert calls == ["ChessBeaconLichessSignOut"]
	assert completed == [(True, None)]
	assert service.state().status is AccountAuthStatus.SIGNED_OUT
	service.close()

def _transport(url: str, timeout: float, headers: dict, method: str = "GET", body: bytes | None = None):
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse

	if method == "DELETE":
		return HTTPResponse(204, {}, b"")
	return HTTPResponse(200, {}, b"{}")
