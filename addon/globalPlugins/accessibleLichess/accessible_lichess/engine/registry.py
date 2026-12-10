"""Durable JSON engine registry, startup reconciliation and safe removal."""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

from .models import (
	EngineCapabilities,
	EngineHealth,
	EngineInstallation,
	EngineOptionKind,
	EngineOptionSpec,
	EnginePreset,
	EngineProfile,
	EngineRole,
)

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1


class RegistryError(ValueError):
	"""Base error for engine registry operations."""


class RegistryPersistenceError(OSError):
	"""Raised when the engine registry cannot be persisted atomically."""


class DuplicateEngineError(RegistryError):
	"""Raised when registering an engine that is already registered."""


def _normalize_path_key(path: str) -> str:
	resolved = str(Path(path).expanduser().resolve())
	return resolved.casefold() if os.name == "nt" else resolved


def _serialize_capabilities(capabilities: EngineCapabilities | None) -> dict[str, Any] | None:
	if capabilities is None:
		return None
	return {
		"advertised_options": sorted(capabilities.advertised_options),
		"unsupported_requested": sorted(capabilities.unsupported_requested),
		"multipv_supported": capabilities.multipv_supported,
		"option_specs": [
			{
				"name": spec.name,
				"kind": spec.kind.value,
				"default": spec.default,
				"minimum": spec.minimum,
				"maximum": spec.maximum,
				"choices": list(spec.choices),
				"managed_by_app": spec.managed_by_app,
			}
			for spec in capabilities.option_specs
		],
	}


def _deserialize_capabilities(raw: Any) -> EngineCapabilities | None:
	if not isinstance(raw, dict):
		return None
	specs: list[EngineOptionSpec] = []
	for item in raw.get("option_specs", ()):
		if not isinstance(item, dict):
			continue
		try:
			specs.append(
				EngineOptionSpec(
					name=str(item["name"]),
					kind=EngineOptionKind(str(item["kind"])),
					default=item.get("default"),
					minimum=item.get("minimum") if isinstance(item.get("minimum"), int) else None,
					maximum=item.get("maximum") if isinstance(item.get("maximum"), int) else None,
					choices=tuple(str(c) for c in item.get("choices", ())),
					managed_by_app=bool(item.get("managed_by_app", False)),
				)
			)
		except (KeyError, ValueError, TypeError):
			continue
	return EngineCapabilities(
		advertised_options=frozenset(str(x) for x in raw.get("advertised_options", ())),
		unsupported_requested=frozenset(str(x) for x in raw.get("unsupported_requested", ())),
		multipv_supported=bool(raw.get("multipv_supported", False)),
		option_specs=tuple(specs),
	)


def _serialize_installation(item: EngineInstallation) -> dict[str, Any]:
	return {
		"installation_id": item.installation_id,
		"family_id": item.family_id,
		"provider_id": item.provider_id,
		"display_name": item.display_name,
		"version": item.version,
		"executable_path": item.executable_path,
		"platform": item.platform,
		"architecture": item.architecture,
		"managed": item.managed,
		"artifact_digest": item.artifact_digest,
		"uci_name": item.uci_name,
		"uci_author": item.uci_author,
		"installed_at": item.installed_at,
		"release_tag": item.release_tag,
		"download_url": item.download_url,
		"source_url": item.source_url,
		"license_name": item.license_name,
		"build_variant": item.build_variant,
		"health": item.health.value,
		"executable_fingerprint": item.executable_fingerprint,
		"capability_status": item.capability_status,
		"capabilities": _serialize_capabilities(item.capabilities),
		"install_dir": item.install_dir,
	}


def _deserialize_installation(raw: dict[str, Any]) -> EngineInstallation | None:
	try:
		health_raw = str(raw.get("health") or EngineHealth.UNKNOWN.value)
		try:
			health = EngineHealth(health_raw)
		except ValueError:
			health = EngineHealth.UNKNOWN
		return EngineInstallation(
			installation_id=str(raw["installation_id"]),
			family_id=str(raw.get("family_id") or "custom"),
			provider_id=str(raw["provider_id"]) if raw.get("provider_id") else None,
			display_name=str(raw["display_name"]),
			version=str(raw["version"]) if raw.get("version") else None,
			executable_path=str(raw["executable_path"]),
			platform=str(raw.get("platform") or "windows"),
			architecture=str(raw.get("architecture") or "unknown"),
			managed=bool(raw.get("managed", False)),
			artifact_digest=str(raw["artifact_digest"]) if raw.get("artifact_digest") else None,
			uci_name=str(raw["uci_name"]) if raw.get("uci_name") else None,
			uci_author=str(raw["uci_author"]) if raw.get("uci_author") else None,
			installed_at=str(raw["installed_at"]) if raw.get("installed_at") else None,
			release_tag=str(raw["release_tag"]) if raw.get("release_tag") else None,
			download_url=str(raw["download_url"]) if raw.get("download_url") else None,
			source_url=str(raw["source_url"]) if raw.get("source_url") else None,
			license_name=str(raw["license_name"]) if raw.get("license_name") else None,
			build_variant=str(raw["build_variant"]) if raw.get("build_variant") else None,
			health=health,
			executable_fingerprint=str(raw["executable_fingerprint"]) if raw.get("executable_fingerprint") else None,
			capability_status=str(raw.get("capability_status") or "unprobed"),
			capabilities=_deserialize_capabilities(raw.get("capabilities")),
			install_dir=str(raw["install_dir"]) if raw.get("install_dir") else None,
		)
	except (KeyError, TypeError, ValueError):
		return None


def _serialize_profile(profile: EngineProfile) -> dict[str, Any]:
	return {
		"installation_id": profile.installation_id,
		"threads": profile.threads,
		"hash_mb": profile.hash_mb,
		"preset": profile.preset.value,
		"uci_options": [[k, v] for k, v in profile.uci_options],
	}


def _deserialize_profile(raw: dict[str, Any]) -> EngineProfile | None:
	try:
		preset_raw = str(raw.get("preset") or EnginePreset.BALANCED.value)
		try:
			preset = EnginePreset(preset_raw)
		except ValueError:
			preset = EnginePreset.CUSTOM
		uci_pairs: list[tuple[str, str | int | bool]] = []
		for item in raw.get("uci_options", ()):
			if isinstance(item, (list, tuple)) and len(item) == 2:
				key, val = str(item[0]), item[1]
				if isinstance(val, (str, int, bool)):
					uci_pairs.append((key, val))
		return EngineProfile(
			installation_id=str(raw["installation_id"]),
			threads=max(1, int(raw.get("threads", 1))),
			hash_mb=max(1, int(raw.get("hash_mb", 64))),
			preset=preset,
			uci_options=tuple(uci_pairs),
		)
	except (KeyError, TypeError, ValueError):
		return None


class EngineRegistry:
	"""Owns installed engine metadata, per-engine profiles, and default selections."""

	def __init__(self, root_dir: Path) -> None:
		self._root_dir = root_dir.resolve()
		self._registry_path = self._root_dir / "registry.json"
		self._lock = threading.RLock()
		self._installations: dict[str, EngineInstallation] = {}
		self._profiles: dict[str, EngineProfile] = {}
		self._default_analysis_id: str | None = None
		self._default_opponent_id: str | None = None
		self._migrated_legacy_paths: set[str] = set()
		self._corrupt_recovered = False
		self._load()

	@property
	def root_dir(self) -> Path:
		return self._root_dir

	@property
	def staging_dir(self) -> Path:
		return self._root_dir / "staging"

	@property
	def downloads_dir(self) -> Path:
		return self._root_dir / "downloads"

	@property
	def corrupt_recovered(self) -> bool:
		return self._corrupt_recovered

	def managed_install_dir(self, provider_id: str, version: str, build_variant: str) -> Path:
		safe_provider = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in provider_id)
		safe_version = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in version)
		safe_variant = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in build_variant)
		return (self._root_dir / safe_provider / safe_version / safe_variant).resolve()

	def list_installations(self) -> tuple[EngineInstallation, ...]:
		with self._lock:
			return tuple(self._installations.values())

	def get_installation(self, installation_id: str | None) -> EngineInstallation | None:
		if not installation_id:
			return None
		with self._lock:
			return self._installations.get(installation_id)

	def find_by_executable_path(self, path: str) -> EngineInstallation | None:
		target_key = _normalize_path_key(path)
		with self._lock:
			for item in self._installations.values():
				if _normalize_path_key(item.executable_path) == target_key:
					return item
		return None

	def find_managed_release(
		self,
		provider_id: str,
		release_tag: str,
		build_variant: str | None = None,
	) -> EngineInstallation | None:
		with self._lock:
			for item in self._installations.values():
				if not item.managed:
					continue
				if (
					item.provider_id == provider_id
					and item.release_tag == release_tag
					and (build_variant is None or item.build_variant == build_variant)
				):
						return item
		return None

	def get_profile(self, installation_id: str) -> EngineProfile:
		with self._lock:
			profile = self._profiles.get(installation_id)
			if profile is None:
				return EngineProfile(installation_id=installation_id)
			return profile

	def save_profile(self, profile: EngineProfile) -> None:
		with self._lock:
			if profile.installation_id not in self._installations:
				raise RegistryError(f"Unknown engine installation: {profile.installation_id}")
			prev = dict(self._profiles)
			self._profiles[profile.installation_id] = profile
			try:
				self._save_locked()
			except Exception:
				self._profiles = prev
				raise

	def default_id(self, role: EngineRole) -> str | None:
		with self._lock:
			return self._default_analysis_id if role is EngineRole.ANALYSIS else self._default_opponent_id

	def default_installation(self, role: EngineRole) -> EngineInstallation | None:
		with self._lock:
			target_id = self._default_analysis_id if role is EngineRole.ANALYSIS else self._default_opponent_id
			return self._installations.get(target_id) if target_id else None

	def set_default(self, role: EngineRole, installation_id: str | None) -> None:
		with self._lock:
			if installation_id is not None and installation_id not in self._installations:
				raise RegistryError(f"Unknown engine installation: {installation_id}")
			prev_a, prev_o = self._default_analysis_id, self._default_opponent_id
			if role is EngineRole.ANALYSIS:
				self._default_analysis_id = installation_id
			else:
				self._default_opponent_id = installation_id
			try:
				self._save_locked()
			except Exception:
				self._default_analysis_id, self._default_opponent_id = prev_a, prev_o
				raise

	def register_installation(
		self,
		installation: EngineInstallation,
		*,
		profile: EngineProfile | None = None,
		set_default_if_unset: bool = False,
	) -> EngineInstallation:
		with self._lock:
			norm_path = _normalize_path_key(installation.executable_path)
			for existing in self._installations.values():
				if existing.installation_id == installation.installation_id:
					continue
				if _normalize_path_key(existing.executable_path) == norm_path:
					raise DuplicateEngineError(
						f"An engine is already registered at {installation.executable_path}"
					)
			prev_installs = dict(self._installations)
			prev_profiles = dict(self._profiles)
			prev_a = self._default_analysis_id
			prev_o = self._default_opponent_id

			self._installations[installation.installation_id] = installation
			if profile is not None:
				self._profiles[installation.installation_id] = profile
			elif installation.installation_id not in self._profiles:
				self._profiles[installation.installation_id] = EngineProfile(
					installation_id=installation.installation_id
				)
			if set_default_if_unset and installation.health is not EngineHealth.MISSING_EXECUTABLE:
				if self._default_analysis_id is None:
					self._default_analysis_id = installation.installation_id
				if self._default_opponent_id is None:
					self._default_opponent_id = installation.installation_id
			try:
				self._save_locked()
			except Exception:
				self._installations = prev_installs
				self._profiles = prev_profiles
				self._default_analysis_id = prev_a
				self._default_opponent_id = prev_o
				raise
			return installation

	def update_installation(self, installation: EngineInstallation) -> EngineInstallation:
		with self._lock:
			if installation.installation_id not in self._installations:
				raise RegistryError(f"Unknown engine installation: {installation.installation_id}")
			prev = dict(self._installations)
			self._installations[installation.installation_id] = installation
			try:
				self._save_locked()
			except Exception:
				self._installations = prev
				raise
			return installation

	def remove_installation(self, installation_id: str) -> EngineInstallation:
		with self._lock:
			existing = self._installations.get(installation_id)
			if existing is None:
				raise RegistryError(f"Unknown engine installation: {installation_id}")
			prev_installs = dict(self._installations)
			prev_profiles = dict(self._profiles)
			prev_a = self._default_analysis_id
			prev_o = self._default_opponent_id

			del self._installations[installation_id]
			self._profiles.pop(installation_id, None)
			if self._default_analysis_id == installation_id:
				self._default_analysis_id = None
			if self._default_opponent_id == installation_id:
				self._default_opponent_id = None
			try:
				self._save_locked()
			except Exception:
				self._installations = prev_installs
				self._profiles = prev_profiles
				self._default_analysis_id = prev_a
				self._default_opponent_id = prev_o
				raise

		if existing.managed and existing.install_dir:
			self._delete_managed_dir_safely(Path(existing.install_dir))
		return existing

	def is_legacy_path_migrated(self, legacy_path: str) -> bool:
		key = _normalize_path_key(legacy_path)
		with self._lock:
			return key in self._migrated_legacy_paths

	def mark_legacy_path_migrated(self, legacy_path: str) -> None:
		key = _normalize_path_key(legacy_path)
		with self._lock:
			if key in self._migrated_legacy_paths:
				return
			prev = set(self._migrated_legacy_paths)
			self._migrated_legacy_paths.add(key)
			try:
				self._save_locked()
			except Exception:
				self._migrated_legacy_paths = prev
				raise

	def reconcile(self) -> None:
		"""Clean staging/download leftovers and verify installed executable existence."""
		for subdir in (self.staging_dir, self.downloads_dir):
			if subdir.exists():
				for child in subdir.iterdir():
					try:
						if child.is_dir():
							shutil.rmtree(child, ignore_errors=True)
						else:
							child.unlink(missing_ok=True)
					except OSError:
						log.debug("Could not clean staging entry %s", child, exc_info=True)
		with self._lock:
			changed = False
			for inst_id, inst in list(self._installations.items()):
				exists = Path(inst.executable_path).is_file()
				if not exists and inst.health is not EngineHealth.MISSING_EXECUTABLE:
					self._installations[inst_id] = replace(inst, health=EngineHealth.MISSING_EXECUTABLE)
					changed = True
				elif exists and inst.health is EngineHealth.MISSING_EXECUTABLE:
					self._installations[inst_id] = replace(inst, health=EngineHealth.UNKNOWN)
					changed = True
			if changed:
				try:
					self._save_locked()
				except RegistryPersistenceError:
					log.warning("Could not persist reconciled engine health", exc_info=True)

	def _delete_managed_dir_safely(self, install_dir: Path) -> None:
		try:
			resolved = install_dir.resolve()
			root = self._root_dir.resolve()
			if resolved == root or resolved in {self.staging_dir.resolve(), self.downloads_dir.resolve()}:
				return
			if os.path.commonpath([str(root), str(resolved)]) != str(root):
				log.warning("Refused to delete managed dir outside engine root: %s", resolved)
				return
			if resolved.exists() and resolved.is_dir():
				shutil.rmtree(resolved, ignore_errors=True)
		except OSError:
			log.warning("Could not remove managed engine directory %s", install_dir, exc_info=True)

	def _load(self) -> None:
		if not self._registry_path.exists():
			return
		try:
			raw = json.loads(self._registry_path.read_text(encoding="utf-8"))
		except (OSError, UnicodeDecodeError, json.JSONDecodeError):
			self._quarantine_corrupt()
			return
		if not isinstance(raw, dict) or raw.get("schema_version") != SCHEMA_VERSION:
			self._quarantine_corrupt()
			return
		for item in raw.get("installations", ()):
			if isinstance(item, dict):
				inst = _deserialize_installation(item)
				if inst is not None:
					self._installations[inst.installation_id] = inst
		for item in raw.get("profiles", ()):
			if isinstance(item, dict):
				prof = _deserialize_profile(item)
				if prof is not None and prof.installation_id in self._installations:
					self._profiles[prof.installation_id] = prof
		da = raw.get("default_analysis_id")
		do = raw.get("default_opponent_id")
		self._default_analysis_id = da if isinstance(da, str) and da in self._installations else None
		self._default_opponent_id = do if isinstance(do, str) and do in self._installations else None
		migrated = raw.get("migrated_legacy_paths")
		if isinstance(migrated, list):
			self._migrated_legacy_paths = {str(p) for p in migrated if isinstance(p, str)}

	def _quarantine_corrupt(self) -> None:
		self._corrupt_recovered = True
		quarantine = self._registry_path.with_name(f"registry.json.corrupt.{int(time.time())}")
		try:
			os.replace(self._registry_path, quarantine)
		except OSError:
			log.warning("Could not quarantine corrupt engine registry", exc_info=True)

	def _save_locked(self) -> None:
		try:
			self._root_dir.mkdir(parents=True, exist_ok=True)
			payload = {
				"schema_version": SCHEMA_VERSION,
				"default_analysis_id": self._default_analysis_id,
				"default_opponent_id": self._default_opponent_id,
				"migrated_legacy_paths": sorted(self._migrated_legacy_paths),
				"installations": [_serialize_installation(i) for i in self._installations.values()],
				"profiles": [_serialize_profile(p) for p in self._profiles.values()],
			}
			tmp_path = self._registry_path.with_name(f"registry.{uuid.uuid4().hex}.tmp")
			tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
			os.replace(tmp_path, self._registry_path)
		except OSError as error:
			raise RegistryPersistenceError(f"Could not save engine registry: {error}") from error


def generate_installation_id(prefix: str = "engine") -> str:
	return f"{prefix}-{uuid.uuid4().hex[:12]}"
