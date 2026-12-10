"""Centralized engine selection, profile resolution and legacy migration."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from .hardware import detect_host_hardware
from .models import (
	AnalysisProfile,
	EngineHealth,
	EngineInstallation,
	EngineOptions,
	EnginePreset,
	EngineProfile,
	EngineRole,
	PresentationPreferences,
)
from .registry import DuplicateEngineError, EngineRegistry, generate_installation_id
from .settings import EngineSettingsSnapshot, EngineSettingsStore

log = logging.getLogger(__name__)


class EngineSelectionService:
	"""Single authority resolving selected engine installations and profiles."""

	def __init__(
		self,
		registry: EngineRegistry,
		settings_store: EngineSettingsStore | None = None,
	) -> None:
		self._registry = registry
		self._settings_store = settings_store
		self._lock = threading.RLock()
		self._listeners: list[Callable[[], None]] = []
		self._migrated = False

	@property
	def registry(self) -> EngineRegistry:
		return self._registry

	@property
	def settings_store(self) -> EngineSettingsStore | None:
		return self._settings_store

	def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
		with self._lock:
			self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				try:
					self._listeners.remove(listener)
				except ValueError:
					pass

		return unsubscribe

	def notify_changed(self) -> None:
		with self._lock:
			listeners = tuple(self._listeners)
		for listener in listeners:
			try:
				listener()
			except Exception:
				log.exception("Engine selection listener failed")

	def migrate_legacy_settings(self) -> EngineInstallation | None:
		"""Idempotently register a legacy ``chessbeaconEngine.path`` as an external engine."""
		if self._settings_store is None:
			return None
		with self._lock:
			if self._migrated:
				return None
			self._migrated = True

		snapshot = self._settings_store.current()
		legacy_path = snapshot.options.path
		if not legacy_path or not legacy_path.strip():
			return None
		cleaned = legacy_path.strip()
		if self._registry.is_legacy_path_migrated(cleaned):
			return self._registry.find_by_executable_path(cleaned)

		existing = self._registry.find_by_executable_path(cleaned)
		if existing is not None:
			self._registry.mark_legacy_path_migrated(cleaned)
			return existing

		exe = Path(cleaned).expanduser()
		exists = exe.is_file()
		resolved_str = str(exe.resolve()) if exists else str(exe)
		host = detect_host_hardware()
		stem = exe.stem or "Custom UCI engine"
		family_id = "stockfish" if "stockfish" in stem.lower() else "custom"
		inst_id = generate_installation_id("external")
		installation = EngineInstallation(
			installation_id=inst_id,
			family_id=family_id,
			provider_id=None,
			display_name=stem,
			version=None,
			executable_path=resolved_str,
			platform=host.os_name,
			architecture=host.native_arch,
			managed=False,
			health=EngineHealth.UNKNOWN if exists else EngineHealth.MISSING_EXECUTABLE,
		)
		threads = max(1, snapshot.options.threads)
		hash_mb = max(1, snapshot.options.hash_mb)
		preset = EnginePreset.BALANCED if (threads == 1 and hash_mb == 64) else EnginePreset.CUSTOM
		profile = EngineProfile(
			installation_id=inst_id,
			threads=threads,
			hash_mb=hash_mb,
			preset=preset,
		)
		try:
			registered = self._registry.register_installation(
				installation,
				profile=profile,
				set_default_if_unset=exists,
			)
		except DuplicateEngineError:
			registered = self._registry.find_by_executable_path(resolved_str)
		self._registry.mark_legacy_path_migrated(cleaned)
		if registered is not None:
			self.notify_changed()
		return registered

	def selected_installation(
		self,
		role: EngineRole,
		*,
		installation_id: str | None = None,
	) -> EngineInstallation | None:
		self.migrate_legacy_settings()
		if installation_id is not None:
			return self._registry.get_installation(installation_id)
		return self._registry.default_installation(role)

	def analysis_profile(self) -> AnalysisProfile:
		if self._settings_store is None:
			return AnalysisProfile()
		opts = self._settings_store.current().options
		return AnalysisProfile(
			multipv=opts.multipv,
			time_limit=opts.time_limit,
			depth_limit=opts.depth_limit,
			node_limit=opts.node_limit,
			pv_length=opts.pv_length,
		)

	def presentation_preferences(self) -> PresentationPreferences:
		if self._settings_store is None:
			return PresentationPreferences()
		opts = self._settings_store.current().options
		return PresentationPreferences(verbosity=opts.verbosity, prefetch=opts.prefetch)

	def resolve_options(
		self,
		role: EngineRole,
		*,
		installation_id: str | None = None,
		base_options: EngineOptions | None = None,
	) -> EngineOptions:
		"""Build effective :class:`EngineOptions` for ``role`` and optional engine override."""
		self.migrate_legacy_settings()
		if base_options is None:
			base_options = (
				self._settings_store.current().options
				if self._settings_store is not None
				else EngineOptions()
			)
		inst = self.selected_installation(role, installation_id=installation_id)
		if inst is None:
			return replace(
				base_options,
				path=None,
				installation_id=None,
				version=None,
				executable_fingerprint=None,
				uci_options=(),
			)
		profile = self._registry.get_profile(inst.installation_id)
		return replace(
			base_options,
			path=inst.executable_path,
			threads=profile.threads,
			hash_mb=profile.hash_mb,
			installation_id=inst.installation_id,
			version=inst.version,
			executable_fingerprint=inst.executable_fingerprint,
			uci_options=profile.uci_options,
		)

	def resolve_snapshot(
		self,
		role: EngineRole = EngineRole.ANALYSIS,
		*,
		installation_id: str | None = None,
	) -> EngineSettingsSnapshot:
		current = (
			self._settings_store.current()
			if self._settings_store is not None
			else EngineSettingsSnapshot(options=EngineOptions())
		)
		return EngineSettingsSnapshot(
			options=self.resolve_options(
				role,
				installation_id=installation_id,
				base_options=current.options,
			),
			exploration_budgets=current.exploration_budgets,
		)

	def set_default_engine(self, role: EngineRole, installation_id: str | None) -> None:
		self._registry.set_default(role, installation_id)
		self._sync_legacy_path_if_analysis(role)
		self.notify_changed()

	def save_engine_profile(self, profile: EngineProfile) -> None:
		self._registry.save_profile(profile)
		if self._settings_store is not None and (
			self._registry.default_id(EngineRole.ANALYSIS) == profile.installation_id
		):
			current = self._settings_store.current()
			updated = replace(
				current.options,
				threads=profile.threads,
				hash_mb=profile.hash_mb,
			)
			self._settings_store.save(
				EngineSettingsSnapshot(
					options=updated,
					exploration_budgets=current.exploration_budgets,
				)
			)
		self.notify_changed()

	def _sync_legacy_path_if_analysis(self, role: EngineRole) -> None:
		if role is not EngineRole.ANALYSIS or self._settings_store is None:
			return
		inst = self._registry.default_installation(EngineRole.ANALYSIS)
		current = self._settings_store.current()
		new_path = inst.executable_path if inst is not None else None
		if current.options.path != new_path:
			profile = self._registry.get_profile(inst.installation_id) if inst is not None else None
			updated = replace(
				current.options,
				path=new_path,
				threads=profile.threads if profile is not None else current.options.threads,
				hash_mb=profile.hash_mb if profile is not None else current.options.hash_mb,
			)
			self._settings_store.save(
				EngineSettingsSnapshot(
					options=updated,
					exploration_budgets=current.exploration_budgets,
				)
			)
