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


def test_platform_chooses_the_game_stream_implementation():
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_streams import (
		AsyncOnlineGameStreamService,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.streams import (
		OnlineGameStreamService,
	)

	class _Session:
		def close(self) -> None:
			pass

	class _Api:
		token = "test-token"

	sync_platform = LichessPlatform(db_path=None)
	try:
		assert isinstance(
			sync_platform.game_stream(_Api(), _Session(), "game0001"), OnlineGameStreamService
		)
	finally:
		sync_platform.close()

	runtime = ApplicationRuntime(name="ChessBeaconGameStreamTestRuntime")
	runtime.start()
	async_platform = LichessPlatform(db_path=None, runtime=runtime)
	try:
		stream = async_platform.game_stream(_Api(), _Session(), "game0001")
		assert isinstance(stream, AsyncOnlineGameStreamService)
		stream.close()
	finally:
		async_platform.close()
		runtime.shutdown(timeout=2.0)


def test_platform_chooses_the_spectator_stream_implementation():
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_streams import (
		AsyncSpectatorStreamService,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import (
		SpectatorStreamService,
	)

	class _Session:
		def close(self) -> None:
			pass

	sync_platform = LichessPlatform(db_path=None)
	try:
		assert isinstance(sync_platform.spectator_stream(_Session(), "game0001"), SpectatorStreamService)
	finally:
		sync_platform.close()

	runtime = ApplicationRuntime(name="ChessBeaconSpectatorTestRuntime")
	runtime.start()
	async_platform = LichessPlatform(db_path=None, runtime=runtime)
	try:
		stream = async_platform.spectator_stream(_Session(), "game0001")
		assert isinstance(stream, AsyncSpectatorStreamService)
		stream.close()
	finally:
		async_platform.close()
		runtime.shutdown(timeout=2.0)


def test_platform_chooses_the_tournament_discovery_implementation():
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_tournament_watch import (
		AsyncTournamentDiscoveryService,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.tournament_watch import (
		TournamentDiscoveryService,
	)

	sync_platform = LichessPlatform(db_path=None)
	try:
		service = sync_platform.tournament_discovery()
		assert isinstance(service, TournamentDiscoveryService)
		# A thread-backed close joins its workers, so the dialog must not call it
		# inline on the UI thread.
		assert service.nonblocking_close is False
		service.close()
	finally:
		sync_platform.close()

	runtime = ApplicationRuntime(name="ChessBeaconTournamentDiscoveryTestRuntime")
	runtime.start()
	async_platform = LichessPlatform(db_path=None, runtime=runtime)
	try:
		service = async_platform.tournament_discovery()
		assert isinstance(service, AsyncTournamentDiscoveryService)
		assert service.nonblocking_close is True
		# The coroutine client shares the platform memory cache, so a list fetched
		# by either implementation is reused within its freshness window, and it
		# schedules its index read through the platform's async gateway.
		assert service._client._cache is async_platform.memory_cache
		assert service._client._gateway is async_platform.async_gateway
		service.close()
	finally:
		async_platform.close()
		runtime.shutdown(timeout=2.0)


def test_platform_chooses_the_challenges_repository_execution_model():
	sync_platform = LichessPlatform(db_path=None)
	try:
		assert sync_platform.challenges._runtime is None
		assert sync_platform.challenges._async_api_factory is None
		assert sync_platform.active_games._runtime is None
		assert sync_platform.active_games._async_api_factory is None
		assert sync_platform.arena._runtime is None
		assert sync_platform.arena._async_client_factory is None
	finally:
		sync_platform.close()

	runtime = ApplicationRuntime(name="ChessBeaconChallengesCompositionRuntime")
	runtime.start()
	async_platform = LichessPlatform(db_path=None, runtime=runtime)
	try:
		assert async_platform.challenges._runtime is runtime
		assert async_platform.challenges._async_api_factory is not None
		assert async_platform.active_games._runtime is runtime
		assert async_platform.active_games._async_api_factory is not None
		assert async_platform.arena._runtime is runtime
		assert async_platform.arena._async_client_factory is not None
	finally:
		async_platform.close()
		runtime.shutdown(timeout=2.0)


def test_platform_with_a_runtime_owns_the_async_transport_and_event_service():
	runtime = ApplicationRuntime(name="ChessBeaconPlatformTestRuntime")
	runtime.start()
	platform = LichessPlatform(db_path=None, runtime=runtime)
	try:
		assert platform.async_transport is not None
		assert platform.async_gateway is not None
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


def test_the_store_stays_open_until_the_runtime_has_stopped():
	"""Closing the platform must not close the store while tasks may still write.

	A cancelled repository task can still be queued behind a redb transaction, so
	the composition root closes the store only after the runtime has stopped
	draining and the database context has exited.
	"""

	def _store_usable(store) -> bool:
		try:
			store.load_active_account_profile()
		except RuntimeError:
			return False
		return True

	sync_platform = LichessPlatform(db_path=None)
	try:
		assert _store_usable(sync_platform.store) is True
	finally:
		sync_platform.close()
	# No owned loop exists, so the platform closes the store itself.
	assert _store_usable(sync_platform.store) is False

	runtime = ApplicationRuntime(name="ChessBeaconStoreOrderingRuntime")
	runtime.start()
	async_platform = LichessPlatform(db_path=None, runtime=runtime)
	try:
		async_platform.close()
		# The runtime may still be finishing a native write.
		assert _store_usable(async_platform.store) is True
	finally:
		runtime.shutdown(timeout=2.0)
		async_platform.close_store()
	assert _store_usable(async_platform.store) is False


def test_a_platform_with_a_runtime_owns_both_blocking_contexts():
	"""Native work gets one owned thread per domain, retired by the runtime."""

	runtime = ApplicationRuntime(name="ChessBeaconBlockingContextsRuntime")
	runtime.start()
	platform = LichessPlatform(db_path=None, runtime=runtime)
	database = platform.blocking.database
	credentials = platform.blocking.credentials
	try:
		assert database is not None
		assert credentials is not None
		assert database.name == "ChessBeacon database"
		assert credentials.name == "ChessBeacon credentials"
		assert database is not credentials
		# Every store-backed and account service received the bundle.
		for service in (
			platform.account_service,
			platform.active_games,
			platform.challenges,
			platform.completed_games,
			platform.game_exports,
			platform.arena,
			platform.broadcasts,
		):
			assert service._blocking is platform.blocking
		assert database.stats().running is True
	finally:
		platform.close()
		report = runtime.shutdown(timeout=2.0)

	assert report.loop_thread_exited is True, report.summary()
	# The shutdown hooks drained and exited both threads before the loop stopped.
	assert database.stats().closed is True
	assert credentials.stats().closed is True
	assert database.stats().running is False
	assert credentials.stats().running is False


def test_a_platform_without_a_runtime_has_no_blocking_contexts():
	platform = LichessPlatform(db_path=None)
	try:
		assert platform.blocking.database is None
		assert platform.blocking.credentials is None
	finally:
		platform.close()

