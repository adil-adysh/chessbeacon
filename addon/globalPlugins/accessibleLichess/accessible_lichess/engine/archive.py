"""Secure ZIP archive validation and extraction into isolated staging directories."""

from __future__ import annotations

import os
import posixpath
import stat
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MAX_ENTRIES = 512
DEFAULT_MAX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024  # 1 GiB
DEFAULT_MAX_ENTRY_BYTES = 512 * 1024 * 1024  # 512 MiB
DEFAULT_MAX_COMPRESSION_RATIO = 100.0
_DISALLOWED_EXECUTABLE_EXTENSIONS = frozenset({
	".bat",
	".cmd",
	".com",
	".cpl",
	".hta",
	".js",
	".jse",
	".msi",
	".msp",
	".pif",
	".ps1",
	".psm1",
	".reg",
	".scr",
	".vbs",
	".vbe",
	".wsf",
	".wsh",
})
_DOS_REPARSE_POINT_FLAG = 0x400


class ArchiveSecurityError(ValueError):
	"""Raised when an archive violates extraction safety rules."""


class ArchiveCorruptError(ValueError):
	"""Raised when an archive cannot be read or fails decompression."""


@dataclass(frozen=True)
class ExtractedArchiveResult:
	staging_dir: Path
	extracted_files: tuple[Path, ...]
	executable_candidates: tuple[Path, ...]
	total_bytes: int


def _validate_member_path(raw_name: str) -> str:
	if not raw_name or "\x00" in raw_name:
		raise ArchiveSecurityError("Archive contains an empty or null-byte entry path")
	if raw_name.startswith(("/", "\\")):
		raise ArchiveSecurityError(f"Archive entry uses an absolute path: {raw_name}")
	if "\\" in raw_name and (raw_name.startswith("\\\\") or (len(raw_name) >= 2 and raw_name[1] == ":")):
			raise ArchiveSecurityError(f"Archive entry uses a Windows drive or UNC path: {raw_name}")
	normalized = raw_name.replace("\\", "/")
	if len(normalized) >= 2 and normalized[1] == ":":
		raise ArchiveSecurityError(f"Archive entry uses a Windows drive path: {raw_name}")
	if normalized.startswith("//"):
		raise ArchiveSecurityError(f"Archive entry uses a UNC path: {raw_name}")
	parts = [part for part in normalized.split("/") if part != ""]
	if not parts:
		raise ArchiveSecurityError(f"Archive entry has no relative path: {raw_name}")
	for part in parts:
		if part in {".", ".."}:
			raise ArchiveSecurityError(f"Archive entry uses path traversal: {raw_name}")
	cleaned = posixpath.normpath(normalized.rstrip("/"))
	if cleaned.startswith(("../", "/")) or cleaned == "..":
		raise ArchiveSecurityError(f"Archive entry escapes staging directory: {raw_name}")
	return cleaned


def _is_symlink_or_reparse(info: zipfile.ZipInfo) -> bool:
	unix_mode = (info.external_attr >> 16) & 0xFFFF
	if stat.S_ISLNK(unix_mode):
		return True
	dos_attrs = info.external_attr & 0xFFFF
	return bool(dos_attrs & _DOS_REPARSE_POINT_FLAG)


def extract_zip_safely(
	archive_path: Path,
	staging_dir: Path,
	*,
	max_entries: int = DEFAULT_MAX_ENTRIES,
	max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
	max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES,
	max_compression_ratio: float = DEFAULT_MAX_COMPRESSION_RATIO,
) -> ExtractedArchiveResult:
	"""Validate and extract a ZIP archive into ``staging_dir`` without ``extractall``."""
	staging_root = staging_dir.resolve()
	staging_root.mkdir(parents=True, exist_ok=True)
	extracted: list[Path] = []
	executables: list[Path] = []
	seen_paths_casefold: set[str] = set()
	total_uncompressed = 0

	try:
		with zipfile.ZipFile(archive_path, "r") as zf:
			infos = zf.infolist()
			if len(infos) > max_entries:
				raise ArchiveSecurityError(
					f"Archive contains {len(infos)} entries, exceeding limit of {max_entries}"
				)
			for info in infos:
				if _is_symlink_or_reparse(info):
					raise ArchiveSecurityError(f"Archive contains a symbolic link or reparse point: {info.filename}")
				if info.is_dir():
					_validate_member_path(info.filename)
					continue
				rel_posix = _validate_member_path(info.filename)
				case_key = rel_posix.casefold()
				if case_key in seen_paths_casefold:
					raise ArchiveSecurityError(f"Archive contains duplicate or colliding entry: {info.filename}")
				seen_paths_casefold.add(case_key)

				if info.file_size < 0 or info.file_size > max_entry_bytes:
					raise ArchiveSecurityError(
						f"Archive entry {info.filename} exceeds maximum allowed size"
					)
				total_uncompressed += info.file_size
				if total_uncompressed > max_uncompressed_bytes:
					raise ArchiveSecurityError("Archive expanded size exceeds maximum allowed limit")
				if info.compress_size > 0:
					ratio = info.file_size / info.compress_size
					if ratio > max_compression_ratio:
						raise ArchiveSecurityError(
							f"Archive entry {info.filename} has excessive compression ratio"
						)
				elif info.file_size > 0:
					raise ArchiveSecurityError(
						f"Archive entry {info.filename} declares zero compressed size for non-empty content"
					)

				suffix = Path(rel_posix).suffix.lower()
				if suffix in _DISALLOWED_EXECUTABLE_EXTENSIONS:
					raise ArchiveSecurityError(
						f"Archive contains disallowed executable or script file: {info.filename}"
					)

				target = (staging_root / Path(*rel_posix.split("/"))).resolve()
				if os.path.commonpath([str(staging_root), str(target)]) != str(staging_root):
					raise ArchiveSecurityError(f"Archive entry escapes staging directory: {info.filename}")
				target.parent.mkdir(parents=True, exist_ok=True)

				actual_size = 0
				with zf.open(info, "r") as src, open(target, "wb") as dst:
					while True:
						chunk = src.read(65536)
						if not chunk:
							break
						actual_size += len(chunk)
						if actual_size > max_entry_bytes:
							raise ArchiveSecurityError(
								f"Archive entry {info.filename} exceeded declared size during extraction"
							)
						dst.write(chunk)
				extracted.append(target)
				if target.suffix.lower() == ".exe":
					executables.append(target)
	except (zipfile.BadZipFile, zlib.error, EOFError) as error:
		raise ArchiveCorruptError(f"Invalid or corrupted ZIP archive: {error}") from error

	return ExtractedArchiveResult(
		staging_dir=staging_root,
		extracted_files=tuple(extracted),
		executable_candidates=tuple(executables),
		total_bytes=total_uncompressed,
	)
