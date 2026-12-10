"""Transactional engine download, verification, extraction, validation and commit."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .archive import ArchiveCorruptError, ArchiveSecurityError, extract_zip_safely
from .download import (
	DownloadError,
	DownloadVerificationError,
	EngineHttpClient,
	verify_sha256_file,
)
from .models import (
	EngineHealth,
	EngineInstallation,
	EngineRelease,
	InstallState,
	ReleaseAsset,
)
from .providers.base import EngineProvider
from .registry import DuplicateEngineError, EngineRegistry, RegistryPersistenceError, generate_installation_id
from .validation import validate_uci_engine

log = logging.getLogger(__name__)

BlockingRunner = Callable[..., Awaitable[Any]]
ProgressCallback = Callable[[InstallState, int, int | None, str | None], None]


class InstallationError(RuntimeError):
	"""User-facing installation failure with a stable reason code."""

	def __init__(self, message: str, *, reason_code: str = "installation_failed") -> None:
		super().__init__(message)
		self.reason_code = reason_code


class DuplicateInstallationError(InstallationError):
	"""Raised when attempting to install an already-installed release asset."""


def _copy_or_move_dir(src: Path, dst: Path) -> None:
	dst.parent.mkdir(parents=True, exist_ok=True)
	if dst.exists():
		shutil.rmtree(dst)
	try:
		os.replace(src, dst)
	except OSError:
		shutil.move(str(src), str(dst))


class EngineInstaller:
	"""Executes the atomic engine installation workflow."""

	def __init__(self, registry: EngineRegistry) -> None:
		self._registry = registry

	async def install_release(
		self,
		*,
		provider: EngineProvider,
		release: EngineRelease,
		asset: ReleaseAsset,
		http_client: EngineHttpClient,
		run_blocking: BlockingRunner,
		authorize_probe: Callable[[], None] | None = None,
		engine_factory: Callable[..., Any] | None = None,
		on_progress: ProgressCallback | None = None,
	) -> EngineInstallation:
		existing = self._registry.find_managed_release(
			provider.provider_id,
			release.release_tag,
			asset.build_variant,
		)
		if existing is not None:
			raise DuplicateInstallationError(
				f"{release.display_name} ({asset.build_variant}) is already installed.",
				reason_code="already_installed",
			)

		op_id = uuid.uuid4().hex[:12]
		archive_path = self._registry.downloads_dir / f"{op_id}-{asset.name}"
		staging_op_dir = self._registry.staging_dir / op_id
		committed_dir: Path | None = None

		def emit(state: InstallState, done: int = 0, total: int | None = None, detail: str | None = None) -> None:
			if on_progress is not None:
				on_progress(state, done, total, detail)

		try:
			emit(InstallState.DOWNLOADING, 0, asset.size_bytes, asset.name)
			await http_client.download_file(
				asset.download_url,
				archive_path,
				allowed_hosts=provider.allowed_hosts,
				expected_size_bytes=asset.size_bytes,
				on_progress=lambda done, total: emit(InstallState.DOWNLOADING, done, total, asset.name),
			)

			emit(InstallState.VERIFYING, 0, None, asset.name)
			if asset.sha256_digest is not None:
				verified = await run_blocking(verify_sha256_file, archive_path, asset.sha256_digest)
				if not verified:
					raise DownloadVerificationError(
						"The downloaded archive failed SHA-256 checksum verification.",
						reason_code="checksum_mismatch",
					)

			emit(InstallState.EXTRACTING, 0, None, asset.name)
			try:
				extracted = await run_blocking(extract_zip_safely, archive_path, staging_op_dir)
			except (ArchiveSecurityError, ArchiveCorruptError) as error:
				raise InstallationError(str(error), reason_code="archive_invalid") from error

			staged_exe = provider.select_executable(extracted.extracted_files)
			if staged_exe is None:
				raise InstallationError(
					"The downloaded archive did not contain a compatible engine executable.",
					reason_code="missing_executable",
				)

			emit(InstallState.TESTING, 0, None, staged_exe.name)
			val_kwargs: dict[str, Any] = {
				"authorize_probe": authorize_probe,
				"display_name": release.display_name,
			}
			if engine_factory is not None:
				val_kwargs["engine_factory"] = engine_factory
			validation = await run_blocking(validate_uci_engine, staged_exe, **val_kwargs)
			if not validation.ok:
				raise InstallationError(
					validation.error or "The engine failed UCI validation.",
					reason_code=validation.reason_code or "uci_validation_failed",
				)

			emit(InstallState.COMMITTING, 0, None, release.display_name)
			target_dir = self._registry.managed_install_dir(
				provider.provider_id,
				release.version,
				asset.build_variant,
			)
			if target_dir.exists():
				target_dir = target_dir.with_name(f"{target_dir.name}-{op_id[:6]}")

			rel_exe = staged_exe.relative_to(extracted.staging_dir)
			final_exe = (target_dir / rel_exe).resolve()
			installation_id = generate_installation_id(provider.provider_id)
			installed_at = datetime.now(UTC).isoformat()
			health = EngineHealth.VALIDATION_PENDING if validation.deferred else EngineHealth.READY
			cap_status = "pending_policy" if validation.deferred else "probed"

			installation = EngineInstallation(
				installation_id=installation_id,
				family_id=provider.family_id,
				provider_id=provider.provider_id,
				display_name=release.display_name,
				version=release.version,
				executable_path=str(final_exe),
				platform=asset.platform,
				architecture=asset.architecture,
				managed=True,
				artifact_digest=asset.sha256_digest,
				uci_name=validation.uci_name,
				uci_author=validation.uci_author,
				installed_at=installed_at,
				release_tag=release.release_tag,
				download_url=asset.download_url,
				source_url=release.source_url or provider.source_url,
				license_name=release.license_name or provider.license_name,
				build_variant=asset.build_variant,
				health=health,
				executable_fingerprint=validation.fingerprint,
				capability_status=cap_status,
				capabilities=validation.capabilities,
				install_dir=str(target_dir),
			)

			def commit_fs_and_registry() -> None:
				_copy_or_move_dir(extracted.staging_dir, target_dir)
				nonlocal committed_dir
				committed_dir = target_dir
				manifest = {
					"installation_id": installation.installation_id,
					"provider_id": installation.provider_id,
					"version": installation.version,
					"release_tag": installation.release_tag,
					"build_variant": installation.build_variant,
					"download_url": installation.download_url,
					"source_url": installation.source_url,
					"license_name": installation.license_name,
					"artifact_digest": installation.artifact_digest,
					"executable_fingerprint": installation.executable_fingerprint,
					"installed_at": installation.installed_at,
				}
				(target_dir / "installation.json").write_text(
					json.dumps(manifest, indent=2),
					encoding="utf-8",
				)
				self._registry.register_installation(installation)

			try:
				await run_blocking(commit_fs_and_registry)
			except (DuplicateEngineError, RegistryPersistenceError, OSError) as error:
				if committed_dir is not None and committed_dir.exists():
					shutil.rmtree(committed_dir, ignore_errors=True)
				if isinstance(error, DuplicateEngineError):
					raise DuplicateInstallationError(str(error), reason_code="already_installed") from error
				raise InstallationError(
					"Could not save the installed engine to the registry.",
					reason_code="registry_write_failed",
				) from error

			emit(InstallState.INSTALLED, 100, 100, release.display_name)
			return installation
		except asyncio.CancelledError:
			emit(InstallState.CANCELLED, 0, None, release.display_name)
			raise
		except (DownloadError, InstallationError):
			raise
		except Exception as error:
			log.exception("Unexpected error installing %s", release.display_name)
			raise InstallationError(
				f"Could not install {release.display_name}.",
				reason_code="unexpected_error",
			) from error
		finally:
			try:
				if archive_path.exists():
					archive_path.unlink(missing_ok=True)
			except OSError:
				pass
			if staging_op_dir.exists():
				shutil.rmtree(staging_op_dir, ignore_errors=True)
