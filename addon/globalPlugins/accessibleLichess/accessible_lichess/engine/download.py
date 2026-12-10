"""Asynchronous HTTPX download and SHA-256 verification for engine providers."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

log = logging.getLogger(__name__)

DEFAULT_MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024  # 512 MiB
DEFAULT_MAX_REDIRECTS = 5
DEFAULT_CONNECT_TIMEOUT = 10.0
DEFAULT_READ_TIMEOUT = 30.0
DEFAULT_CHUNK_SIZE = 65536


class DownloadError(OSError):
	"""User-facing download failure with a stable reason code."""

	def __init__(self, message: str, *, reason_code: str = "download_failed") -> None:
		super().__init__(message)
		self.reason_code = reason_code


class DownloadSecurityError(DownloadError):
	"""Raised when a URL or redirect destination violates the provider allowlist."""


class DownloadRateLimitError(DownloadError):
	"""Raised when the upstream release host throttles requests."""


class DownloadVerificationError(DownloadError):
	"""Raised when archive size or SHA-256 digest verification fails."""


@dataclass(frozen=True)
class DownloadResult:
	file_path: Path
	bytes_downloaded: int
	final_url: str


def normalize_sha256_digest(raw_digest: str | None) -> str | None:
	if not raw_digest:
		return None
	value = raw_digest.strip().lower()
	if value.startswith("sha256:"):
		value = value.split(":", 1)[1].strip()
	if len(value) == 64 and all(ch in "0123456789abcdef" for ch in value):
		return value
	return None


def verify_sha256_file(path: Path, expected_sha256: str) -> bool:
	"""Verify a downloaded file's SHA-256 digest without loading it into memory."""
	normalized = normalize_sha256_digest(expected_sha256)
	if normalized is None:
		return False
	digest = hashlib.sha256()
	with open(path, "rb") as handle:
		while True:
			chunk = handle.read(DEFAULT_CHUNK_SIZE)
			if not chunk:
				break
			digest.update(chunk)
	return digest.hexdigest().lower() == normalized


def _validate_url(url: str, allowed_hosts: frozenset[str]) -> str:
	parsed = urlparse(url)
	if parsed.scheme.lower() != "https":
		raise DownloadSecurityError(
			f"Refused non-HTTPS URL for engine download: {parsed.scheme or 'unknown'}",
			reason_code="insecure_scheme",
		)
	host = (parsed.hostname or "").lower()
	if not host or host not in allowed_hosts:
		raise DownloadSecurityError(
			f"Refused unapproved download host: {host or 'unknown'}",
			reason_code="disallowed_host",
		)
	return url


class EngineHttpClient:
	"""Isolated async HTTPX client for engine metadata and archive downloads."""

	def __init__(
		self,
		*,
		user_agent: str = "ChessBeacon-EngineManager",
		connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
		read_timeout: float = DEFAULT_READ_TIMEOUT,
		max_download_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
		transport: httpx.AsyncBaseTransport | None = None,
	) -> None:
		self._user_agent = user_agent
		self._timeout = httpx.Timeout(
			connect=connect_timeout,
			read=read_timeout,
			write=20.0,
			pool=10.0,
		)
		self._max_download_bytes = max_download_bytes
		self._transport_override = transport
		self._client: httpx.AsyncClient | None = None

	def _ensure_client(self) -> httpx.AsyncClient:
		if self._client is None:
			kwargs: dict[str, Any] = {
				"timeout": self._timeout,
				"follow_redirects": False,
				"headers": {"User-Agent": self._user_agent},
			}
			if self._transport_override is not None:
				kwargs["transport"] = self._transport_override
			self._client = httpx.AsyncClient(**kwargs)
		return self._client

	async def aclose(self) -> None:
		client = self._client
		self._client = None
		if client is not None:
			await client.aclose()

	async def fetch_json(
		self,
		url: str,
		*,
		allowed_hosts: Iterable[str],
		headers: dict[str, str] | None = None,
	) -> Any:
		"""Fetch JSON metadata from an allowlisted HTTPS endpoint."""
		hosts = frozenset(h.lower() for h in allowed_hosts)
		current_url = _validate_url(url, hosts)
		client = self._ensure_client()
		req_headers = {"Accept": "application/vnd.github+json"}
		if headers:
			req_headers.update(headers)
		for _ in range(DEFAULT_MAX_REDIRECTS + 1):
			try:
				response = await client.get(current_url, headers=req_headers)
			except httpx.TimeoutException as error:
				raise DownloadError(
					"Timed out while checking for engine releases.",
					reason_code="network_timeout",
				) from error
			except httpx.HTTPError as error:
				raise DownloadError(
					"Could not connect to check for engine releases. Check your internet connection.",
					reason_code="network_unavailable",
				) from error
			if response.status_code in {301, 302, 303, 307, 308}:
				location = response.headers.get("location")
				if not location:
					raise DownloadError("Server returned an incomplete redirect.", reason_code="invalid_redirect")
				current_url = _validate_url(urljoin(current_url, location), hosts)
				continue
			if response.status_code in {403, 429}:
				remaining = response.headers.get("x-ratelimit-remaining")
				if response.status_code == 429 or remaining == "0":
					raise DownloadRateLimitError(
						"GitHub API rate limit reached. Try again later or use cached release details.",
						reason_code="rate_limited",
					)
			if response.status_code >= 400:
				raise DownloadError(
					f"Release server returned HTTP {response.status_code}.",
					reason_code=f"http_{response.status_code}",
				)
			try:
				return json.loads(response.content.decode("utf-8"))
			except (UnicodeDecodeError, json.JSONDecodeError) as error:
				raise DownloadError(
					"Release metadata was invalid or incomplete.",
					reason_code="invalid_metadata",
				) from error
		raise DownloadError("Too many redirects while fetching release metadata.", reason_code="too_many_redirects")

	async def download_file(
		self,
		url: str,
		destination_path: Path,
		*,
		allowed_hosts: Iterable[str],
		expected_size_bytes: int | None = None,
		on_progress: Callable[[int, int | None], None] | None = None,
	) -> DownloadResult:
		"""Stream an allowlisted HTTPS asset to ``destination_path``."""
		hosts = frozenset(h.lower() for h in allowed_hosts)
		current_url = _validate_url(url, hosts)
		client = self._ensure_client()
		destination_path.parent.mkdir(parents=True, exist_ok=True)
		temp_path = destination_path.with_suffix(destination_path.suffix + ".part")

		try:
			for _ in range(DEFAULT_MAX_REDIRECTS + 1):
				try:
					async with client.stream("GET", current_url) as response:
						if response.status_code in {301, 302, 303, 307, 308}:
							location = response.headers.get("location")
							if not location:
								raise DownloadError(
									"Server returned an incomplete redirect.",
									reason_code="invalid_redirect",
								)
							current_url = _validate_url(urljoin(current_url, location), hosts)
							continue
						if response.status_code in {403, 429}:
							remaining = response.headers.get("x-ratelimit-remaining")
							if response.status_code == 429 or remaining == "0":
								raise DownloadRateLimitError(
									"Download server rate limit reached. Try again later.",
									reason_code="rate_limited",
								)
						if response.status_code >= 400:
							raise DownloadError(
								f"Engine download failed with HTTP {response.status_code}.",
								reason_code=f"http_{response.status_code}",
							)

						content_length_raw = response.headers.get("content-length")
						total_bytes = int(content_length_raw) if content_length_raw and content_length_raw.isdigit() else expected_size_bytes
						if total_bytes is not None and total_bytes > self._max_download_bytes:
							raise DownloadVerificationError(
								"The engine archive exceeds the maximum allowed download size.",
								reason_code="oversized_download",
							)
						if (
							expected_size_bytes is not None
							and total_bytes is not None
							and total_bytes != expected_size_bytes
						):
							raise DownloadVerificationError(
								"The download size did not match the release metadata.",
								reason_code="size_mismatch",
							)

						written = 0
						if on_progress is not None:
							on_progress(0, total_bytes)
						with open(temp_path, "wb") as handle:  # noqa: ASYNC230
							async for chunk in response.aiter_bytes(DEFAULT_CHUNK_SIZE):
								if not chunk:
									continue
								written += len(chunk)
								if written > self._max_download_bytes:
									raise DownloadVerificationError(
										"The engine archive exceeded the maximum allowed download size.",
										reason_code="oversized_download",
									)
								if expected_size_bytes is not None and written > expected_size_bytes:
									raise DownloadVerificationError(
										"The downloaded file exceeded the expected release size.",
										reason_code="size_mismatch",
									)
								try:
									handle.write(chunk)
								except OSError as error:
									raise DownloadError(
										"Could not write the downloaded engine file. Check available disk space.",
										reason_code="disk_write_failed",
									) from error
								if on_progress is not None:
									on_progress(written, total_bytes)

						if expected_size_bytes is not None and written != expected_size_bytes:
							raise DownloadVerificationError(
								"The engine download was incomplete.",
								reason_code="incomplete_download",
							)
						if total_bytes is not None and written != total_bytes:
							raise DownloadVerificationError(
								"The engine download was incomplete.",
								reason_code="incomplete_download",
							)
						temp_path.replace(destination_path)
						return DownloadResult(
							file_path=destination_path,
							bytes_downloaded=written,
							final_url=current_url,
						)
				except httpx.TimeoutException as error:
					raise DownloadError(
						"The engine download timed out.",
						reason_code="network_timeout",
					) from error
				except httpx.HTTPError as error:
					raise DownloadError(
						"The engine download was interrupted by a network error.",
						reason_code="network_interrupted",
					) from error
			raise DownloadError("Too many redirects during engine download.", reason_code="too_many_redirects")
		except (asyncio.CancelledError, Exception):
			_unlink_quietly(temp_path)
			raise


def _unlink_quietly(path: Path) -> None:
	try:
		if path.exists():
			path.unlink()
	except OSError:
		pass
