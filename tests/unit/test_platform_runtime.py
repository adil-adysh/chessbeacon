"""Composition tests: the platform owns its async transport through the runtime."""

from __future__ import annotations

import asyncio

from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
	ApplicationRuntime,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_streams import (
	AsyncAccountEventService,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.sync_service import LichessPlatform


class _FakeSyncClient:
	"""Stands in for ``AuthenticatedLichessClient`` at the factory boundary."""

	def __init__(self, token: str) -> None:
		self.token = token


def test_platform_without_a_runtime_keeps_the_synchronous_event_service():
	platform = LichessPlatform(db_path=None)
	try:
		assert platform.runtime is None
		assert platform.async_transport is None
	finally:
		platform.close()


def test_platform_with_a_runtime_owns_the_async_transport_and_event_service():
	runtime = ApplicationRuntime(name="ChessBeaconPlatformTestRuntime")
	runtime.start()
	platform = LichessPlatform(db_path=None, runtime=runtime)
	try:
		assert platform.async_transport is not None
		factory = platform.account_service._account_events_factory
		service = factory(
			_FakeSyncClient("test-token"),
			lambda event: None,
			lambda state: None,
		)
		assert isinstance(service, AsyncAccountEventService)
		assert service.state.value == "disconnected"
	finally:
		platform.close()

	transport = platform.async_transport
	assert transport is not None
	report = runtime.shutdown(timeout=2.0)
	assert report.loop_thread_exited is True, report.summary()

	# The runtime's shutdown hook closed the transport: it refuses new work.
	try:
		asyncio.run(transport.probe())
	except OSError:
		pass
	else:  # pragma: no cover - must not happen
		raise AssertionError("the Lichess HTTP transport survived runtime shutdown")
