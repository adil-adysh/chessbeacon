"""Reproducibly vendor and verify the pure-Python asynchronous networking stack.

The NVDA runtime provides ``asyncio`` but not an asynchronous HTTP client (see
``docs/nvda_runtime_compatibility.md``). ChessBeacon vendors HTTPX and its
pure-Python dependencies so that no pip install, system Python, or native
extension is needed on the user's machine.

Every download is pinned to an exact wheel and SHA-256. The extracted trees are
recorded in ``vendor/async_stack_manifest.json`` (per-file SHA-256), which the
verification mode re-checks; CI runs the default verification mode.

``certifi`` and ``idna`` are intentionally *not* vendored: NVDA already ships
both inside ``library.zip``, and shadowing them from our ``vendor`` directory
would change TLS trust and IDNA behaviour for every other NVDA add-on.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

VENDOR_RELATIVE = Path("addon/globalPlugins/accessibleLichess/vendor")
DOC_RELATIVE = Path("addon/doc")
MANIFEST_NAME = "async_stack_manifest.json"


@dataclass(frozen=True)
class PinnedPackage:
	name: str
	version: str
	filename: str
	url: str
	wheel_sha256: str
	packages: tuple[str, ...]
	#: License files to copy out of ``*.dist-info/licenses/``.
	licenses: tuple[str, ...]

	@property
	def distribution(self) -> str:
		return f"{self.name}-{self.version}"


PINNED_PACKAGES: tuple[PinnedPackage, ...] = (
	PinnedPackage(
		name="httpx",
		version="0.29.0",
		filename="httpx-0.29.0-py3-none-any.whl",
		url=(
			"https://files.pythonhosted.org/packages/82/c6/"
			"dddba524648da23345e446e6413530474e19e44122dba752d34ae7c4ae57/"
			"httpx-0.29.0-py3-none-any.whl"
		),
		wheel_sha256="6734dcf742ced6e8018e45d3f9f7728975b6b3e1085a24f3e2c056069d858bd1",
		packages=("httpx",),
		licenses=("LICENSE.md",),
	),
	PinnedPackage(
		name="httpcore",
		version="1.0.9",
		filename="httpcore-1.0.9-py3-none-any.whl",
		url=(
			"https://files.pythonhosted.org/packages/7e/f5/"
			"f66802a942d491edb555dd61e3a9961140fd64c90bce1eafd741609d334d/"
			"httpcore-1.0.9-py3-none-any.whl"
		),
		wheel_sha256="2d400746a40668fc9dec9810239072b40b4484b640a8c38fd654a024c7a1bf55",
		packages=("httpcore",),
		licenses=("LICENSE.md",),
	),
	PinnedPackage(
		name="h11",
		version="0.16.0",
		filename="h11-0.16.0-py3-none-any.whl",
		url=(
			"https://files.pythonhosted.org/packages/04/4b/"
			"29cac41a4d98d144bf5f6d33995617b185d14b22401f75ca86f384e87ff1/"
			"h11-0.16.0-py3-none-any.whl"
		),
		wheel_sha256="63cf8bbe7522de3bf65932fda1d9c2772064ffb3dae62d55932da54b31cb6c86",
		packages=("h11",),
		licenses=("LICENSE.txt",),
	),
	PinnedPackage(
		name="anyio",
		version="4.16.0",
		filename="anyio-4.16.0-py3-none-any.whl",
		url=(
			"https://files.pythonhosted.org/packages/a9/16/"
			"7757fb84c819accc7d7e9af5291b261e4abb8627ee040f99e7d35ef2457a/"
			"anyio-4.16.0-py3-none-any.whl"
		),
		wheel_sha256="c66ae634e0b8228396b801741beb3294326d4b6102f7bba4041c0dfb58c29026",
		packages=("anyio",),
		licenses=("LICENSE",),
	),
	PinnedPackage(
		name="sniffio",
		version="1.3.1",
		filename="sniffio-1.3.1-py3-none-any.whl",
		url=(
			"https://files.pythonhosted.org/packages/e9/44/"
			"75a9c9421471a6c4805dbf2356f7c181a29c1879239abab1ea2cc8f38b40/"
			"sniffio-1.3.1-py3-none-any.whl"
		),
		wheel_sha256="2f6da418d1f1e0fddd844478f41680e794e6051915791a034ff65e5f100525a2",
		packages=("sniffio",),
		licenses=("LICENSE", "LICENSE.APACHE2", "LICENSE.MIT"),
	),
)

#: Runtime modules deliberately supplied by NVDA instead of by this manifest.
NVDA_PROVIDED = ("certifi", "idna", "typing_extensions")


def repo_root() -> Path:
	return Path(__file__).resolve().parents[1]


def _sha256_bytes(data: bytes) -> str:
	return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
	digest = hashlib.sha256()
	with path.open("rb") as handle:
		for chunk in iter(lambda: handle.read(256 * 1024), b""):
			digest.update(chunk)
	return digest.hexdigest()


def _walk_files(root: Path) -> list[Path]:
	return sorted(
		path
		for path in root.rglob("*")
		if path.is_file() and "__pycache__" not in path.parts and path.suffix not in {".pyc", ".pyo"}
	)


def _manifest_path(root: Path) -> Path:
	return root / VENDOR_RELATIVE / MANIFEST_NAME


def _build_manifest(root: Path) -> dict[str, object]:
	"""Describe the vendored files currently on disk."""
	packages: dict[str, object] = {}
	for pinned in PINNED_PACKAGES:
		package_dir = root / VENDOR_RELATIVE / pinned.packages[0]
		if not package_dir.is_dir():
			raise RuntimeError(f"Vendored package directory missing: {package_dir}")
		files = {
			path.relative_to(package_dir).as_posix(): _sha256_file(path) for path in _walk_files(package_dir)
		}
		packages[pinned.distribution] = {
			"name": pinned.name,
			"version": pinned.version,
			"wheel": pinned.filename,
			"wheel_sha256": pinned.wheel_sha256,
			"license_document": f"addon/doc/{pinned.name}-LICENSE.txt",
			"files": files,
		}
	return {
		"schema": 1,
		"description": (
			"Vendored pure-Python async networking stack. Generated by "
			"scripts/vendor_async_dependencies.py --sync; verified by default mode."
		),
		"nvda_provided": list(NVDA_PROVIDED),
		"packages": packages,
	}


def verify(root: Path | None = None) -> list[str]:
	"""Return a list of integrity problems (empty means verified)."""
	root = root or repo_root()
	manifest_path = _manifest_path(root)
	if not manifest_path.is_file():
		return [f"Missing vendor manifest: {manifest_path.relative_to(root).as_posix()}"]
	try:
		manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
	except (OSError, ValueError) as error:
		return [f"Unreadable vendor manifest: {error}"]
	packages = manifest.get("packages")
	if not isinstance(packages, dict):
		return ["Vendor manifest has no packages section"]
	errors: list[str] = []
	for distribution, entry in packages.items():
		if not isinstance(entry, dict):
			errors.append(f"Malformed manifest entry for {distribution}")
			continue
		name = str(entry.get("name", distribution))
		package_dir = root / VENDOR_RELATIVE / name
		files = entry.get("files")
		if not isinstance(files, dict):
			errors.append(f"Manifest entry for {distribution} has no file list")
			continue
		if not package_dir.is_dir():
			errors.append(f"Missing vendored package: {package_dir.relative_to(root).as_posix()}")
			continue
		for relative, expected in sorted(files.items()):
			target = package_dir / relative
			if not target.is_file():
				errors.append(f"Missing vendored file: {name}/{relative}")
				continue
			actual = _sha256_file(target)
			if actual != expected:
				errors.append(f"Hash mismatch for {name}/{relative}")
		on_disk = {path.relative_to(package_dir).as_posix() for path in _walk_files(package_dir)}
		for unexpected in sorted(on_disk.difference(files)):
			errors.append(f"Unexpected vendored file: {name}/{unexpected}")
		license_document = entry.get("license_document")
		if isinstance(license_document, str) and not (root / license_document).is_file():
			errors.append(f"Missing license document: {license_document}")
	return errors


def _license_path(extract_dir: Path, distribution: str, license_name: str) -> Path | None:
	"""Locate a license file; wheels put it either under ``licenses/`` or beside it."""
	dist_info = extract_dir / f"{distribution}.dist-info"
	for candidate in (dist_info / "licenses" / license_name, dist_info / license_name):
		if candidate.is_file():
			return candidate
	return None


def _download_wheel(pinned: PinnedPackage, tmp_dir: Path) -> Path:
	wheel_path = tmp_dir / pinned.filename
	if not wheel_path.is_file():
		with urllib.request.urlopen(pinned.url, timeout=120) as response:
			raw = response.read()
		actual = _sha256_bytes(raw)
		if actual != pinned.wheel_sha256:
			raise RuntimeError(
				f"Wheel SHA-256 mismatch for {pinned.filename}: expected {pinned.wheel_sha256}, got {actual}"
			)
		wheel_path.write_bytes(raw)
	extract_dir = tmp_dir / pinned.distribution
	if extract_dir.is_dir():
		shutil.rmtree(extract_dir)
	with zipfile.ZipFile(wheel_path) as archive:
		archive.extractall(extract_dir)
	return extract_dir


def sync(root: Path | None = None) -> dict[str, object]:
	"""Download, verify, extract and record the pinned async stack."""
	root = root or repo_root()
	vendor_dir = root / VENDOR_RELATIVE
	vendor_dir.mkdir(parents=True, exist_ok=True)
	doc_dir = root / DOC_RELATIVE
	doc_dir.mkdir(parents=True, exist_ok=True)
	with tempfile.TemporaryDirectory() as tmp:
		tmp_dir = Path(tmp)
		for pinned in PINNED_PACKAGES:
			extract_dir = _download_wheel(pinned, tmp_dir)
			for package in pinned.packages:
				source = extract_dir / package
				if not source.is_dir():
					raise RuntimeError(f"{pinned.filename} does not contain {package}/")
				target = vendor_dir / package
				if target.is_dir():
					shutil.rmtree(target)
				shutil.copytree(source, target)
			license_texts = []
			for license_name in pinned.licenses:
				license_path = _license_path(extract_dir, pinned.distribution, license_name)
				if license_path is None:
					raise RuntimeError(f"{pinned.filename} is missing license {license_name}")
				license_texts.append(license_path.read_text(encoding="utf-8", errors="replace"))
			document = doc_dir / f"{pinned.name}-LICENSE.txt"
			document.write_text(
				f"{pinned.name} {pinned.version}\n"
				f"Source: {pinned.url}\n"
				f"Wheel SHA-256: {pinned.wheel_sha256}\n\n" + "\n\n".join(license_texts),
				encoding="utf-8",
			)
		for pinned in PINNED_PACKAGES:
			package_dir = vendor_dir / pinned.packages[0]
			for stale in package_dir.rglob("__pycache__"):
				shutil.rmtree(stale, ignore_errors=True)
		manifest = _build_manifest(root)
		_manifest_path(root).write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
	errors = verify(root)
	if errors:
		raise RuntimeError("; ".join(errors))
	return manifest


def _summary(root: Path) -> str:
	manifest = json.loads(_manifest_path(root).read_text(encoding="utf-8"))
	packages = manifest.get("packages", {})
	total_files = sum(len(entry.get("files", {})) for entry in packages.values())
	total_bytes = 0
	for name in packages:
		package_dir = root / VENDOR_RELATIVE / name.split("-")[0]
		for path in _walk_files(package_dir):
			total_bytes += path.stat().st_size
	versions = ", ".join(f"{entry['name']}=={entry['version']}" for entry in packages.values())
	return f"Verified vendored async stack: {versions} ({total_files} files, {total_bytes / 1024:.0f} KiB)"


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--sync", action="store_true", help="Download pinned wheels, extract them, rewrite the manifest.")
	args = parser.parse_args(argv)
	root = repo_root()
	if args.sync:
		sync(root)
	errors = verify(root)
	if errors:
		for error in errors:
			print(error, file=sys.stderr)
		return 1
	print(_summary(root))
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
