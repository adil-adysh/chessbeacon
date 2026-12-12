"""Reproducible vendoring & integrity verification for native dependencies."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PinnedWheel:
	name: str
	version: str
	filename: str
	url: str
	wheel_sha256: str
	file_hashes: dict[str, str]


PINNED_REDB = PinnedWheel(
	name="redb",
	version="0.6.0",
	filename="redb-0.6.0-cp312-abi3-win_amd64.whl",
	url="https://files.pythonhosted.org/packages/a6/d7/23fc5c7f6766e3cfed3eb5e80ee3bfefeb6b5fb96bf5cf44ee7dd2c9ec54/redb-0.6.0-cp312-abi3-win_amd64.whl",
	wheel_sha256="ba63fdea183891033ebf3effbf11e19783977330b626d911440642044c109145",
	file_hashes={
		"addon/globalPlugins/accessibleLichess/vendor/redb/__init__.py": "e4b7a7bdc361ea072b65abac53aa332c16228d084f71d8ef823a4918f41530cf",
		"addon/globalPlugins/accessibleLichess/vendor/redb/redb.pyd": "4027c123689b25935613fe2e1e16a2031af89e547b3222a59b5ca053beae55cb",
		"addon/globalPlugins/accessibleLichess/vendor/redb/LICENSE-APACHE": "1eb85fc97224598dad1852b5d6483bbcf0aa8608790dcc657a5a2a761ae9c8c6",
		"addon/globalPlugins/accessibleLichess/vendor/redb/LICENSE-MIT": "9f6e62e68848ff457ef84db8aac2709c65979708daac38edf17f534025e5681f",
		"addon/doc/redb-LICENSE-APACHE.txt": "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
		"addon/doc/redb-LICENSE-MIT.txt": "9dc47584f810f4a0f88197b590bf428b154dc5a7f87237c06a39720241e0461f",
	},
)

PINNED_PYTZ = PinnedWheel(
	name="pytz",
	version="2026.6",
	filename="pytz-2026.6-py2.py3-none-any.whl",
	url="https://pypi.org/pypi/pytz/2026.6/json",
	wheel_sha256="7fed3fee8fd6bd4a2b7b75a8d56021d0624127bf69bd5691f115db929ac570b3",
	file_hashes={
		"addon/globalPlugins/accessibleLichess/vendor/pytz/__init__.py": "fc1fd9833e92030005bfaef70fbaed208ceed055fef4400952ff2ea76d70fbba",
		"addon/globalPlugins/accessibleLichess/vendor/pytz/LICENSE.txt": "be8b1a37ebe26c592a90f6c0eb33103a7f383ce2f4d7498c0af9a526990a07b8",
		"addon/globalPlugins/accessibleLichess/vendor/pytz/zoneinfo/Asia/Kolkata": "e90c341036cb7203200e293cb3b513267e104a39a594f35e195254e6bc0a17cf",
		"addon/globalPlugins/accessibleLichess/vendor/pytz/zoneinfo/UTC": "8b85846791ab2c8a5463c83a5be3c043e2570d7448434d41398969ed47e3e6f2",
		"addon/doc/pytz-LICENSE.txt": "be8b1a37ebe26c592a90f6c0eb33103a7f383ce2f4d7498c0af9a526990a07b8",
	},
)

PINNED_WHEELS = (PINNED_REDB, PINNED_PYTZ)


def _sha256_bytes(data: bytes) -> str:
	return hashlib.sha256(data).hexdigest()


def verify_vendored(repo_root: Path) -> list[str]:
	errors: list[str] = []
	for wheel in PINNED_WHEELS:
		for rel_path, expected in wheel.file_hashes.items():
			target = repo_root / rel_path
			if not target.is_file():
				errors.append(f"Missing vendored file: {rel_path}")
				continue
			data = target.read_bytes()
			if target.suffix.casefold() in {".py", ".txt"}:
				# Git may check text files out with CRLF on Windows; the pinned
				# wheel hashes describe their canonical LF contents.
				data = data.replace(b"\r\n", b"\n")
			actual = _sha256_bytes(data)
			if actual != expected:
				errors.append(f"Hash mismatch for {rel_path}: expected {expected}, got {actual}")
	return errors


def _download_and_extract_wheel(wheel: PinnedWheel, tmp_dir: Path) -> Path:
	import json

	meta = json.loads(
		urllib.request.urlopen(f"https://pypi.org/pypi/{wheel.name}/{wheel.version}/json", timeout=15)
		.read()
		.decode("utf-8")
	)
	urls = [u for u in meta.get("urls", []) if u.get("filename") == wheel.filename]
	if not urls:
		raise RuntimeError(f"Could not locate {wheel.filename} in PyPI metadata")
	raw = urllib.request.urlopen(urls[0]["url"], timeout=60).read()
	actual_wheel_hash = _sha256_bytes(raw)
	if actual_wheel_hash != wheel.wheel_sha256:
		raise RuntimeError(
			f"Wheel SHA-256 mismatch for {wheel.filename}: expected {wheel.wheel_sha256}, got {actual_wheel_hash}"
		)
	whl_path = tmp_dir / wheel.filename
	whl_path.write_bytes(raw)
	extract_dir = tmp_dir / f"extracted_{wheel.name}"
	with zipfile.ZipFile(whl_path) as archive:
		archive.extractall(extract_dir)
	return extract_dir


def sync_vendored(repo_root: Path) -> None:
	with tempfile.TemporaryDirectory() as tmp:
		tmp_dir = Path(tmp)
		# 1. redb
		redb_extract = _download_and_extract_wheel(PINNED_REDB, tmp_dir)
		redb_vendor = repo_root / "addon/globalPlugins/accessibleLichess/vendor/redb"
		if redb_vendor.exists():
			shutil.rmtree(redb_vendor)
		shutil.copytree(redb_extract / "redb", redb_vendor)
		licenses_dir = redb_extract / f"redb-{PINNED_REDB.version}.dist-info/licenses"
		shutil.copy2(licenses_dir / "LICENSE-APACHE", redb_vendor / "LICENSE-APACHE")
		shutil.copy2(licenses_dir / "LICENSE-MIT", redb_vendor / "LICENSE-MIT")
		shutil.copy2(licenses_dir / "LICENSE-APACHE", repo_root / "addon/doc/redb-LICENSE-APACHE.txt")
		shutil.copy2(licenses_dir / "LICENSE-MIT", repo_root / "addon/doc/redb-LICENSE-MIT.txt")

		# 2. pytz
		pytz_extract = _download_and_extract_wheel(PINNED_PYTZ, tmp_dir)
		pytz_vendor = repo_root / "addon/globalPlugins/accessibleLichess/vendor/pytz"
		if pytz_vendor.exists():
			shutil.rmtree(pytz_vendor)
		shutil.copytree(pytz_extract / "pytz", pytz_vendor)
		pytz_lic = pytz_extract / f"pytz-{PINNED_PYTZ.version}.dist-info/LICENSE.txt"
		shutil.copy2(pytz_lic, pytz_vendor / "LICENSE.txt")
		shutil.copy2(pytz_lic, repo_root / "addon/doc/pytz-LICENSE.txt")
	errors = verify_vendored(repo_root)
	if errors:
		raise RuntimeError("; ".join(errors))


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description="Verify or reproducibly sync vendored native dependencies.")
	parser.add_argument("--sync", action="store_true", help="Download and extract pinned wheel with SHA-256 verification.")
	args = parser.parse_args(argv)
	repo_root = Path(__file__).resolve().parents[1]
	if args.sync:
		sync_vendored(repo_root)
		summary = ", ".join(f"{w.name}=={w.version}" for w in PINNED_WHEELS)
		print(f"Synced and verified {summary}")
		return 0
	errors = verify_vendored(repo_root)
	if errors:
		for err in errors:
			print(err, file=sys.stderr)
		return 1
	total_files = sum(len(w.file_hashes) for w in PINNED_WHEELS)
	summary = ", ".join(f"{w.name}=={w.version}" for w in PINNED_WHEELS)
	print(f"Verified vendored {summary} ({total_files} files)")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
