"""Tests for async engine downloads, SHA-256 verification and secure ZIP extraction."""

from __future__ import annotations

import asyncio
import hashlib
import zipfile
from pathlib import Path

import httpx
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.engine.archive import (
	ArchiveCorruptError,
	ArchiveSecurityError,
	extract_zip_safely,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.download import (
	DownloadRateLimitError,
	DownloadSecurityError,
	DownloadVerificationError,
	EngineHttpClient,
	verify_sha256_file,
)


def test_download_streams_verifies_sha256_and_reports_progress(tmp_path: Path):
	data = b"StockfishArchivePayload" * 10000
	sha = hashlib.sha256(data).hexdigest()

	def handler(request: httpx.Request) -> httpx.Response:
		if request.url.host == "github.com":
			return httpx.Response(
				302,
				headers={"location": "https://objects.githubusercontent.com/sf_19.zip"},
			)
		return httpx.Response(
			200,
			headers={"content-length": str(len(data))},
			content=data,
		)

	async def run() -> None:
		progress_events: list[tuple[int, int | None]] = []
		client = EngineHttpClient(transport=httpx.MockTransport(handler))
		dest = tmp_path / "sf_19.zip"
		try:
			res = await client.download_file(
				"https://github.com/official-stockfish/Stockfish/releases/download/sf_19/sf_19.zip",
				dest,
				allowed_hosts=("github.com", "objects.githubusercontent.com"),
				expected_size_bytes=len(data),
				on_progress=lambda done, total: progress_events.append((done, total)),
			)
			assert res.bytes_downloaded == len(data)
			assert dest.read_bytes() == data
			assert progress_events[-1] == (len(data), len(data))
			assert verify_sha256_file(dest, f"sha256:{sha}") is True
			assert verify_sha256_file(dest, "0" * 64) is False
		finally:
			await client.aclose()

	asyncio.run(run())


def test_download_rejects_disallowed_redirect_and_rate_limit(tmp_path: Path):
	def bad_redirect(_request: httpx.Request) -> httpx.Response:
		return httpx.Response(302, headers={"location": "https://evil.example.com/sf.zip"})

	def rate_limited(_request: httpx.Request) -> httpx.Response:
		return httpx.Response(429, headers={"x-ratelimit-remaining": "0"})

	async def run() -> None:
		c1 = EngineHttpClient(transport=httpx.MockTransport(bad_redirect))
		try:
			with pytest.raises(DownloadSecurityError):
				await c1.download_file(
					"https://github.com/sf.zip",
					tmp_path / "bad.zip",
					allowed_hosts=("github.com",),
				)
			assert not (tmp_path / "bad.zip.part").exists()
		finally:
			await c1.aclose()

		c2 = EngineHttpClient(transport=httpx.MockTransport(rate_limited))
		try:
			with pytest.raises(DownloadRateLimitError):
				await c2.fetch_json(
					"https://api.github.com/repos/official-stockfish/Stockfish/releases",
					allowed_hosts=("api.github.com",),
				)
		finally:
			await c2.aclose()

	asyncio.run(run())


def test_download_rejects_size_mismatch_and_cleans_part_file(tmp_path: Path):
	def handler(_request: httpx.Request) -> httpx.Response:
		return httpx.Response(200, headers={"content-length": "100"}, content=b"short")

	async def run() -> None:
		client = EngineHttpClient(transport=httpx.MockTransport(handler))
		try:
			with pytest.raises(DownloadVerificationError):
				await client.download_file(
					"https://github.com/sf.zip",
					tmp_path / "sf.zip",
					allowed_hosts=("github.com",),
					expected_size_bytes=50,
				)
			assert not (tmp_path / "sf.zip").exists()
			assert not (tmp_path / "sf.zip.part").exists()
		finally:
			await client.aclose()

	asyncio.run(run())


def test_extract_zip_safely_valid_and_security_violations(tmp_path: Path):
	valid_zip = tmp_path / "valid.zip"
	with zipfile.ZipFile(valid_zip, "w") as zf:
		zf.writestr("stockfish/stockfish-windows-x86-64.exe", b"MZ-fake-exe")
		zf.writestr("stockfish/COPYING.txt", b"GPLv3")
		zf.writestr("stockfish/nn.nnue", b"nnue-data")

	res = extract_zip_safely(valid_zip, tmp_path / "stage_ok")
	assert len(res.executable_candidates) == 1
	assert res.executable_candidates[0].name == "stockfish-windows-x86-64.exe"
	assert (tmp_path / "stage_ok" / "stockfish" / "COPYING.txt").exists()

	for bad_name, member in (
		("traversal.zip", "../escape.exe"),
		("absolute.zip", "/Windows/System32/evil.exe"),
		("drive.zip", "C:\\evil.exe"),
		("unc.zip", "\\\\server\\share\\evil.exe"),
		("script.zip", "stockfish/install.ps1"),
	):
		zpath = tmp_path / bad_name
		with zipfile.ZipFile(zpath, "w") as zf:
			zf.writestr(member, b"bad")
		with pytest.raises(ArchiveSecurityError):
			extract_zip_safely(zpath, tmp_path / f"stage_{bad_name}")

	# Case-insensitive collision
	dup_zip = tmp_path / "dup.zip"
	with zipfile.ZipFile(dup_zip, "w") as zf:
		zf.writestr("Stockfish.exe", b"a")
		zf.writestr("stockfish.exe", b"b")
	with pytest.raises(ArchiveSecurityError):
		extract_zip_safely(dup_zip, tmp_path / "stage_dup")

	# Symlink entry
	sym_zip = tmp_path / "sym.zip"
	with zipfile.ZipFile(sym_zip, "w") as zf:
		info = zipfile.ZipInfo("link.exe")
		info.create_system = 3
		info.external_attr = (0o120777 << 16)
		zf.writestr(info, b"/etc/passwd")
	with pytest.raises(ArchiveSecurityError):
		extract_zip_safely(sym_zip, tmp_path / "stage_sym")

	# Corrupt archive
	corrupt = tmp_path / "corrupt.zip"
	corrupt.write_bytes(b"not a zip file")
	with pytest.raises(ArchiveCorruptError):
		extract_zip_safely(corrupt, tmp_path / "stage_corrupt")
