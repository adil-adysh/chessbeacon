"""Application-level engine management coordinator."""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from ..engine.hardware import detect_host_hardware
from ..engine.models import (
	EngineHealth,
	EngineInstallation,
	EngineProfile,
	EngineRelease,
	EngineRole,
	HostHardwareInfo,
	InstallState,
	ReleaseAsset,
)
from ..engine.registry import DuplicateEngineError, EngineRegistry, generate_installation_id
from ..engine.selection import EngineSelectionService
from ..engine.validation import validate_uci_engine
from .blocking import BlockingWorkerPort, run_blocking
from .runtime import ApplicationRuntime, RuntimeClosed, Submission, TaskScope, TaskScopeKind

log = logging.getLogger(__name__)

EngineOperationError = Exception | asyncio.CancelledError


class EngineCataloguePort(Protocol):
	def providers(self) -> tuple[Any, ...]: ...
	def get_provider(self, provider_id: str) -> Any | None: ...
	def cached_releases(self, provider_id: str) -> Any: ...
	async def refresh_provider(self, provider_id: str, http_client: Any, *, include_prereleases: bool = False) -> Any: ...


class EngineInstallerPort(Protocol):
	async def install_release(
		self,
		*,
		provider: Any,
		release: EngineRelease,
		asset: ReleaseAsset,
		http_client: Any,
		run_blocking: Callable[..., Awaitable[Any]],
		authorize_probe: Callable[[], None] | None = None,
		engine_factory: Callable[..., Any] | None = None,
		on_progress: Callable[[InstallState, int, int | None, str | None], None] | None = None,
	) -> EngineInstallation: ...


@dataclass(frozen=True)
class EngineOperationStatus:
	operation_id: str | None = None
	kind: str | None = None  # "install", "update", "test", "refresh", "add"
	state: InstallState = InstallState.AVAILABLE
	provider_id: str | None = None
	release_tag: str | None = None
	display_name: str | None = None
	bytes_done: int = 0
	total_bytes: int | None = None
	percent: int | None = None
	message: str = ""
	error: str | None = None

	@property
	def active(self) -> bool:
		return self.state.is_active


@dataclass(frozen=True)
class UpdateCheckResult:
	installation_id: str
	update_available: bool
	current_version: str | None
	latest_release: EngineRelease | None
	recommended_asset: ReleaseAsset | None
	message: str


@dataclass(frozen=True)
class EngineManagerSnapshot:
	installations: tuple[EngineInstallation, ...]
	default_analysis_id: str | None
	default_opponent_id: str | None
	host: HostHardwareInfo
	operation: EngineOperationStatus
	last_installed_id: str | None = None
	offline_catalogue_stale: bool = False


class EngineManagerController:
	"""Owns engine registry operations, downloads, validation and updates."""

	def __init__(
		self,
		*,
		registry: EngineRegistry,
		selection: EngineSelectionService,
		catalogue: EngineCataloguePort,
		installer: EngineInstallerPort,
		http_client: Any,
		runtime: ApplicationRuntime | None = None,
		blocking_worker: BlockingWorkerPort | None = None,
		authorize_probe: Callable[[], None] | None = None,
		authorize_search: Callable[[], None] | None = None,
		on_retire_engine: Callable[[str, str], None] | None = None,
	) -> None:
		self._registry = registry
		self._selection = selection
		self._catalogue = catalogue
		self._installer = installer
		self._http_client = http_client
		self._runtime = runtime
		self._blocking_worker = blocking_worker
		self._authorize_probe = authorize_probe
		self._authorize_search = authorize_search
		self._on_retire_engine = on_retire_engine
		self._host = detect_host_hardware()
		self._lock = threading.RLock()
		self._listeners: list[Callable[[EngineManagerSnapshot], None]] = []
		self._operation = EngineOperationStatus()
		self._active_submission: Submission | None = None
		self._active_op_id: str | None = None
		self._last_percent_reported: int = -1
		self._last_installed_id: str | None = None
		self._closed = False
		self._scope: TaskScope | None = (
			runtime.create_scope("engine-manager", kind=TaskScopeKind.INFRASTRUCTURE)
			if runtime is not None
			else None
		)

	@property
	def registry(self) -> EngineRegistry:
		return self._registry

	@property
	def selection(self) -> EngineSelectionService:
		return self._selection

	@property
	def catalogue(self) -> EngineCataloguePort:
		return self._catalogue

	@property
	def host(self) -> HostHardwareInfo:
		return self._host

	def snapshot(self) -> EngineManagerSnapshot:
		with self._lock:
			stale = False
			for provider in self._catalogue.providers():
				if self._catalogue.cached_releases(provider.provider_id).stale:
					stale = True
					break
			return EngineManagerSnapshot(
				installations=self._registry.list_installations(),
				default_analysis_id=self._registry.default_id(EngineRole.ANALYSIS),
				default_opponent_id=self._registry.default_id(EngineRole.OPPONENT),
				host=self._host,
				operation=self._operation,
				last_installed_id=self._last_installed_id,
				offline_catalogue_stale=stale,
			)

	def subscribe(self, listener: Callable[[EngineManagerSnapshot], None]) -> Callable[[], None]:
		with self._lock:
			self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				try:
					self._listeners.remove(listener)
				except ValueError:
					pass

		return unsubscribe

	def _emit(self) -> None:
		snap = self.snapshot()
		with self._lock:
			listeners = tuple(self._listeners)
		for listener in listeners:
			try:
				listener(snap)
			except Exception:
				log.exception("Engine manager listener failed")

	async def _run_blocking(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
		return await run_blocking(self._blocking_worker, fn, *args, **kwargs)

	def reconcile_startup(self) -> None:
		self._registry.reconcile()
		self._selection.migrate_legacy_settings()
		self._emit()

	def set_default(self, installation_id: str, role: EngineRole) -> None:
		self._selection.set_default_engine(role, installation_id)
		self._emit()

	def save_profile(self, profile: EngineProfile) -> None:
		self._selection.save_engine_profile(profile)
		self._emit()

	def cancel_operation(self) -> bool:
		with self._lock:
			if not self._operation.active or self._active_submission is None:
				return False
			self._operation = replace(
				self._operation,
				state=InstallState.CANCELLING,
				message="Cancelling operation...",
			)
			submission = self._active_submission
		self._emit()
		submission.cancel()
		return True

	def start_refresh_catalogue(
		self,
		provider_id: str = "stockfish",
		*,
		on_complete: Callable[[Any, EngineOperationError | None], None] | None = None,
	) -> Submission | None:
		with self._lock:
			if self._closed:
				return None
			if self._operation.active:
				raise RuntimeError("Another engine operation is already in progress.")
			op_id = uuid.uuid4().hex[:10]
			self._active_op_id = op_id
			self._operation = EngineOperationStatus(
				operation_id=op_id,
				kind="refresh",
				state=InstallState.RESOLVING_RELEASE,
				provider_id=provider_id,
				display_name=provider_id,
				message="Checking available engine releases...",
			)
		self._emit()

		async def work() -> Any:
			return await self._catalogue.refresh_provider(provider_id, self._http_client)

		return self._submit_operation(op_id, work, on_complete=on_complete)

	def start_install(
		self,
		provider_id: str,
		release: EngineRelease,
		asset: ReleaseAsset | None = None,
		*,
		on_complete: Callable[[EngineInstallation | None, EngineOperationError | None], None] | None = None,
	) -> Submission | None:
		provider = self._catalogue.get_provider(provider_id)
		if provider is None:
			raise ValueError(f"Unknown engine provider: {provider_id}")
		selected_asset = asset or provider.select_compatible_asset(release, self._host)
		if selected_asset is None:
			raise ValueError("No compatible release build is available for this computer.")

		with self._lock:
			if self._closed:
				return None
			if self._operation.active:
				raise RuntimeError("Another engine download or installation is already in progress.")
			op_id = uuid.uuid4().hex[:10]
			self._active_op_id = op_id
			self._last_percent_reported = -1
			self._operation = EngineOperationStatus(
				operation_id=op_id,
				kind="install",
				state=InstallState.DOWNLOADING,
				provider_id=provider_id,
				release_tag=release.release_tag,
				display_name=release.display_name,
				total_bytes=selected_asset.size_bytes,
				percent=0,
				message=f"Downloading {release.display_name}...",
			)
		self._emit()

		def on_progress(state: InstallState, done: int, total: int | None, detail: str | None) -> None:
			with self._lock:
				if self._active_op_id != op_id or self._operation.state is InstallState.CANCELLING:
					return
				percent = None
				if state is InstallState.DOWNLOADING and total and total > 0:
					percent = min(100, int((done * 100) / total))
					bucket = (percent // 10) * 10
					if bucket == self._last_percent_reported and percent < 100:
						return
					self._last_percent_reported = bucket
				elif state is self._operation.state and state is not InstallState.DOWNLOADING:
					return
				msg = _progress_message(release.display_name, state, percent)
				self._operation = replace(
					self._operation,
					state=state,
					bytes_done=done,
					total_bytes=total,
					percent=percent,
					message=msg,
				)
			self._emit()

		async def work() -> EngineInstallation:
			installed = await self._installer.install_release(
				provider=provider,
				release=release,
				asset=selected_asset,
				http_client=self._http_client,
				run_blocking=self._run_blocking,
				authorize_probe=self._authorize_probe,
				on_progress=on_progress,
			)
			with self._lock:
				self._last_installed_id = installed.installation_id
			self._selection.notify_changed()
			return installed

		return self._submit_operation(op_id, work, on_complete=on_complete)

	def start_add_external_engine(
		self,
		executable_path: str | Path,
		*,
		display_name: str | None = None,
		on_complete: Callable[[EngineInstallation | None, EngineOperationError | None], None] | None = None,
	) -> Submission | None:
		path = Path(executable_path).expanduser()
		with self._lock:
			if self._closed:
				return None
			if self._operation.active:
				raise RuntimeError("Another engine operation is already in progress.")
			op_id = uuid.uuid4().hex[:10]
			self._active_op_id = op_id
			self._operation = EngineOperationStatus(
				operation_id=op_id,
				kind="add",
				state=InstallState.TESTING,
				display_name=display_name or path.stem,
				message="Validating selected UCI engine...",
			)
		self._emit()

		async def work() -> EngineInstallation:
			def validate_and_register() -> EngineInstallation:
				resolved = str(path.resolve()) if path.exists() else str(path)
				existing = self._registry.find_by_executable_path(resolved)
				if existing is not None:
					raise DuplicateEngineError(f"This engine is already registered as {existing.display_name}.")
				validation = validate_uci_engine(
					path,
					authorize_probe=self._authorize_probe,
					display_name=display_name or path.stem,
				)
				if not validation.ok:
					raise ValueError(validation.error or "The selected file is not a valid UCI engine.")
				label = (display_name or "").strip() or validation.uci_name or path.stem or "Custom UCI engine"
				family_id = "stockfish" if "stockfish" in label.lower() else "custom"
				inst = EngineInstallation(
					installation_id=generate_installation_id("external"),
					family_id=family_id,
					provider_id=None,
					display_name=label,
					version=None,
					executable_path=resolved,
					platform=self._host.os_name,
					architecture=self._host.native_arch,
					managed=False,
					uci_name=validation.uci_name,
					uci_author=validation.uci_author,
					health=EngineHealth.VALIDATION_PENDING if validation.deferred else EngineHealth.READY,
					executable_fingerprint=validation.fingerprint,
					capability_status="pending_policy" if validation.deferred else "probed",
					capabilities=validation.capabilities,
				)
				registered = self._registry.register_installation(inst)
				self._selection.notify_changed()
				return registered

			return await self._run_blocking(validate_and_register)

		return self._submit_operation(op_id, work, on_complete=on_complete)

	def start_test_engine(
		self,
		installation_id: str,
		*,
		allow_search: bool = False,
		on_complete: Callable[[EngineInstallation | None, EngineOperationError | None], None] | None = None,
	) -> Submission | None:
		inst = self._registry.get_installation(installation_id)
		if inst is None:
			raise ValueError("Selected engine was not found.")
		with self._lock:
			if self._closed:
				return None
			if self._operation.active:
				raise RuntimeError("Another engine operation is already in progress.")
			op_id = uuid.uuid4().hex[:10]
			self._active_op_id = op_id
			self._operation = EngineOperationStatus(
				operation_id=op_id,
				kind="test",
				state=InstallState.TESTING,
				display_name=inst.display_name,
				message=f"Testing {inst.display_name}...",
			)
		self._emit()

		async def work() -> EngineInstallation:
			def run_test() -> EngineInstallation:
				validation = validate_uci_engine(
					inst.executable_path,
					authorize_probe=self._authorize_probe,
					authorize_search=self._authorize_search,
					allow_search_test=allow_search,
					display_name=inst.display_name,
				)
				if validation.deferred:
					updated = replace(
						inst,
						health=EngineHealth.VALIDATION_PENDING,
						capability_status="pending_policy",
						executable_fingerprint=validation.fingerprint or inst.executable_fingerprint,
					)
					self._registry.update_installation(updated)
					return updated
				if not validation.ok:
					new_health = (
						EngineHealth.MISSING_EXECUTABLE
						if validation.reason_code == "missing_executable"
						else EngineHealth.VALIDATION_FAILED
					)
					updated = replace(inst, health=new_health)
					self._registry.update_installation(updated)
					raise ValueError(validation.error or "Engine test failed.")
				updated = replace(
					inst,
					health=EngineHealth.READY,
					uci_name=validation.uci_name or inst.uci_name,
					uci_author=validation.uci_author or inst.uci_author,
					capabilities=validation.capabilities or inst.capabilities,
					capability_status="probed",
					executable_fingerprint=validation.fingerprint or inst.executable_fingerprint,
				)
				self._registry.update_installation(updated)
				self._selection.notify_changed()
				return updated

			return await self._run_blocking(run_test)

		return self._submit_operation(op_id, work, on_complete=on_complete)

	def remove_engine(
		self,
		installation_id: str,
		*,
		active_analysis_ids: tuple[str, ...] = (),
		active_opponent_ids: tuple[str, ...] = (),
		cancel_active_analysis: Callable[[], None] | None = None,
	) -> EngineInstallation:
		inst = self._registry.get_installation(installation_id)
		if inst is None:
			raise ValueError("Selected engine was not found.")
		if installation_id in active_opponent_ids:
			raise RuntimeError(
				f"{inst.display_name} is currently used by an active computer game. "
				"Finish or pause and close that game before removing it."
			)
		if installation_id in active_analysis_ids:
			if cancel_active_analysis is None:
				raise RuntimeError(
					f"{inst.display_name} is currently running an analysis search. "
					"Stop analysis before removing it."
				)
			cancel_active_analysis()
		if self._on_retire_engine is not None:
			self._on_retire_engine(installation_id, inst.executable_path)
		removed = self._registry.remove_installation(installation_id)
		self._selection.notify_changed()
		self._emit()
		return removed

	def check_update_sync(self, installation_id: str) -> UpdateCheckResult:
		"""Compare an installed managed engine against cached catalogue releases."""
		inst = self._registry.get_installation(installation_id)
		if inst is None:
			raise ValueError("Selected engine was not found.")
		if not inst.managed or not inst.provider_id:
			return UpdateCheckResult(
				installation_id=installation_id,
				update_available=False,
				current_version=inst.version,
				latest_release=None,
				recommended_asset=None,
				message="Manual external engines do not support automatic update checks.",
			)
		provider = self._catalogue.get_provider(inst.provider_id)
		if provider is None:
			return UpdateCheckResult(
				installation_id=installation_id,
				update_available=False,
				current_version=inst.version,
				latest_release=None,
				recommended_asset=None,
				message="No update provider is registered for this engine.",
			)
		snapshot = self._catalogue.cached_releases(inst.provider_id)
		if not snapshot.releases:
			return UpdateCheckResult(
				installation_id=installation_id,
				update_available=False,
				current_version=inst.version,
				latest_release=None,
				recommended_asset=None,
				message="No release metadata is cached yet. Refresh releases to check for updates.",
			)
		latest = snapshot.releases[0]
		asset = provider.select_compatible_asset(latest, self._host)
		if latest.release_tag == inst.release_tag:
			return UpdateCheckResult(
				installation_id=installation_id,
				update_available=False,
				current_version=inst.version,
				latest_release=latest,
				recommended_asset=asset,
				message=f"{inst.display_name} is up to date.",
			)
		return UpdateCheckResult(
			installation_id=installation_id,
			update_available=True,
			current_version=inst.version,
			latest_release=latest,
			recommended_asset=asset,
			message=f"{latest.display_name} is available as an update.",
		)

	def _submit_operation(
		self,
		op_id: str,
		work: Callable[[], Awaitable[Any]],
		*,
		on_complete: Callable[[Any, EngineOperationError | None], None] | None = None,
	) -> Submission | None:
		if self._runtime is None or self._scope is None:
			return None

		async def runner() -> Any:
			try:
				result = await work()
			except asyncio.CancelledError as error:
				with self._lock:
					if self._active_op_id == op_id:
						self._active_op_id = None
						self._active_submission = None
						self._operation = EngineOperationStatus(
							operation_id=op_id,
							kind=self._operation.kind,
							state=InstallState.CANCELLED,
							display_name=self._operation.display_name,
							message="Operation cancelled.",
						)
				self._emit()
				if on_complete is not None:
					on_complete(None, error)
				raise
			except Exception as error:  # noqa: BLE001
				with self._lock:
					if self._active_op_id == op_id:
						self._active_op_id = None
						self._active_submission = None
						self._operation = EngineOperationStatus(
							operation_id=op_id,
							kind=self._operation.kind,
							state=InstallState.FAILED,
							display_name=self._operation.display_name,
							message=str(error),
							error=str(error),
						)
				self._emit()
				if on_complete is not None:
					on_complete(None, error)
				return None
			else:
				with self._lock:
					if self._active_op_id == op_id:
						self._active_op_id = None
						self._active_submission = None
						self._operation = EngineOperationStatus(
							operation_id=op_id,
							kind=self._operation.kind,
							state=InstallState.INSTALLED,
							display_name=self._operation.display_name,
							percent=100,
							message=f"{self._operation.display_name or 'Operation'} is ready.",
						)
				self._emit()
				if on_complete is not None:
					on_complete(result, None)
				return result

		try:
			submission = self._scope.submit(runner, owner="engine_manager", name=f"engine-{op_id}")
		except RuntimeClosed as error:
			with self._lock:
				self._active_op_id = None
				self._operation = EngineOperationStatus(
					operation_id=op_id,
					state=InstallState.FAILED,
					message="ChessBeacon is shutting down.",
					error=str(error),
				)
			self._emit()
			return None
		with self._lock:
			self._active_submission = submission
		return submission

	def shutdown(self) -> None:
		with self._lock:
			self._closed = True
			submission = self._active_submission
			scope = self._scope
			self._active_submission = None
		if submission is not None:
			submission.cancel()
		if scope is not None:
			scope.close()


def _progress_message(name: str, state: InstallState, percent: int | None) -> str:
	if state is InstallState.DOWNLOADING:
		if percent is not None:
			return f"Downloading {name}. {percent} percent."
		return f"Downloading {name}."
	if state is InstallState.VERIFYING:
		return "Verifying downloaded files."
	if state is InstallState.EXTRACTING:
		return f"Installing {name}."
	if state is InstallState.TESTING:
		return "Testing the engine."
	if state is InstallState.COMMITTING:
		return f"Finishing installation of {name}."
	if state is InstallState.INSTALLED:
		return f"{name} is installed and ready."
	return f"{name} ({state.value})."
