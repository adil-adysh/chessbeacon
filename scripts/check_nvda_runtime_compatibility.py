"""Validate ChessBeacon runtime dependencies against NVDA's embedded Python distribution."""

from __future__ import annotations

import argparse
import ast
import struct
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

_NVDA_DEFAULT_DIR = Path(r"C:\Program Files\NVDA")

# Documented public stdlib modules omitted from NVDA 2026.x's bundled Python 3.13 distribution.
BASELINE_NVDA_OMITTED_STDLIB: frozenset[str] = frozenset({
	"antigravity",
	"cProfile",
	"compileall",
	"curses",
	"dbm",
	"ensurepip",
	"fcntl",
	"filecmp",
	"fileinput",
	"graphlib",
	"grp",
	"idlelib",
	"imaplib",
	"mailbox",
	"modulefinder",
	"optparse",
	"pickletools",
	"poplib",
	"posix",
	"profile",
	"pstats",
	"pty",
	"pwd",
	"pyclbr",
	"readline",
	"resource",
	"sched",
	"shelve",
	"site",
	"smtplib",
	"sqlite3",
	"sre_compile",
	"sre_constants",
	"sre_parse",
	"symtable",
	"syslog",
	"tabnanny",
	"termios",
	"this",
	"timeit",
	"tkinter",
	"trace",
	"turtle",
	"turtledemo",
	"venv",
	"wsgiref",
	"zipapp",
	"zoneinfo",
})

# Non-Windows runtime DLLs known to be supplied inside NVDA 2026.x's install directory.
BASELINE_NVDA_RUNTIME_DLLS: frozenset[str] = frozenset({
	"python3.dll",
	"python313.dll",
	"vcruntime140.dll",
	"vcruntime140_1.dll",
	"msvcp140.dll",
})

_WINDOWS_SYSTEM_DLL_PREFIXES = (
	"kernel32.dll",
	"ntdll.dll",
	"user32.dll",
	"advapi32.dll",
	"crypt32.dll",
	"bcrypt.dll",
	"bcryptprimitives.dll",
	"ws2_32.dll",
	"shell32.dll",
	"ole32.dll",
	"api-ms-win-",
	"ext-ms-win-",
)

_NVDA_RUNTIME_MODULES: frozenset[str] = frozenset({
	"wx",
	"gui",
	"globalPluginHandler",
	"scriptHandler",
	"NVDAObjects",
	"NVDAHelper",
	"addonHandler",
	"braille",
	"speech",
	"config",
	"api",
	"controlTypes",
	"eventHandler",
	"inputCore",
	"keyboardHandler",
	"languageHandler",
	"logHandler",
	"tones",
	"ui",
	"winUser",
	"globalVars",
	"nvwave",
	"textInfos",
	"configobj",
})


@dataclass(frozen=True)
class ImportRecord:
	path: str
	line: int
	module: str
	optional: bool
	reason: str


@dataclass(frozen=True)
class NativeExtensionReport:
	path: str
	machine: int
	dll_imports: tuple[str, ...]
	missing_dlls: tuple[str, ...]


@dataclass(frozen=True)
class CompatibilityReport:
	nvda_version: str | None
	python_arch: str
	runtime_source: str
	mandatory_missing: tuple[ImportRecord, ...]
	optional_missing: tuple[ImportRecord, ...]
	native_extensions: tuple[NativeExtensionReport, ...]
	addon_issues: tuple[str, ...]

	@property
	def ok(self) -> bool:
		return (
			not self.mandatory_missing
			and not self.addon_issues
			and all(not ext.missing_dlls and ext.machine == 0x8664 for ext in self.native_extensions)
		)


def _is_type_checking_guard(test: ast.expr) -> bool:
	return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
		isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
	)


def _handles_import_error(handlers: list[ast.ExceptHandler]) -> bool:
	handled_names = {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}
	for handler in handlers:
		if handler.type is None:
			return True
		if isinstance(handler.type, ast.Name) and handler.type.id in handled_names:
			return True
		if isinstance(handler.type, ast.Tuple):
			for elt in handler.type.elts:
				if isinstance(elt, ast.Name) and elt.id in handled_names:
					return True
	return False


def collect_imports(source: str, path: str) -> list[ImportRecord]:
	"""Extract module imports classified as mandatory vs optional/try-except-guarded."""
	tree = ast.parse(source)
	records: list[ImportRecord] = []

	def visit(node: ast.AST, *, optional: bool, reason: str) -> None:
		if isinstance(node, ast.If) and _is_type_checking_guard(node.test):
			for child in node.orelse:
				visit(child, optional=optional, reason=reason)
			return
		if isinstance(node, ast.Try):
			has_import_handler = _handles_import_error(node.handlers)
			try_opt = optional or has_import_handler
			try_reason = "try/except ImportError" if has_import_handler else reason
			for child in node.body:
				visit(child, optional=try_opt, reason=try_reason)
			for handler in node.handlers:
				is_compat_handler = (
					isinstance(handler.type, ast.Name)
					and handler.type.id in {"ImportError", "ModuleNotFoundError", "NameError"}
				) or has_import_handler
				visit(
					handler,
					optional=optional or is_compat_handler,
					reason="fallback except handler" if is_compat_handler else reason,
				)
			for child in (*node.orelse, *node.finalbody):
				visit(child, optional=optional, reason=reason)
			return
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_default_redb_loader":
			for child in node.body:
				visit(child, optional=True, reason="lazy storage loader with memory fallback")
			return
		if isinstance(node, ast.Import):
			for alias in node.names:
				records.append(ImportRecord(path, node.lineno, alias.name.split(".")[0], optional, reason))
			return
		if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
			records.append(ImportRecord(path, node.lineno, node.module.split(".")[0], optional, reason))
			return
		for child in ast.iter_child_nodes(node):
			visit(child, optional=optional, reason=reason)

	visit(tree, optional=False, reason="mandatory")
	return records


def inspect_pe_imports(pyd_path: Path) -> tuple[int, tuple[str, ...]]:
	"""Parse Windows PE header and Import Directory Table without third-party dependencies."""
	raw = pyd_path.read_bytes()
	pe_off = struct.unpack_from("<I", raw, 0x3C)[0]
	machine = struct.unpack_from("<H", raw, pe_off + 4)[0]
	nsec = struct.unpack_from("<H", raw, pe_off + 6)[0]
	opt_sz = struct.unpack_from("<H", raw, pe_off + 20)[0]
	opt_off = pe_off + 24
	magic = struct.unpack_from("<H", raw, opt_off)[0]
	dd_off = opt_off + (112 if magic == 0x20B else 96)
	imp_rva, _imp_sz = struct.unpack_from("<II", raw, dd_off + 8)
	if imp_rva == 0:
		return machine, ()
	sec_off = opt_off + opt_sz
	sections: list[tuple[int, int, int]] = []
	for idx in range(nsec):
		s = sec_off + idx * 40
		vsz, va, rsz, rptr = struct.unpack_from("<IIII", raw, s + 8)
		sections.append((va, max(vsz, rsz), rptr))

	def rva_to_offset(rva: int) -> int:
		for va, sz, rptr in sections:
			if va <= rva < va + sz:
				return rptr + (rva - va)
		raise ValueError(f"Invalid RVA 0x{rva:x}")

	off = rva_to_offset(imp_rva)
	dlls: list[str] = []
	while True:
		orig_ft, ts, fwd, name_rva, ft = struct.unpack_from("<IIIII", raw, off)
		if not (orig_ft or ts or fwd or name_rva or ft):
			break
		name_off = rva_to_offset(name_rva)
		end = raw.index(0, name_off)
		dlls.append(raw[name_off:end].decode("ascii", errors="replace"))
		off += 20
	return machine, tuple(dlls)


def _discover_nvda_omitted_stdlib(nvda_dir: Path | None) -> tuple[frozenset[str], set[str], str, str | None]:
	if nvda_dir is not None and (nvda_dir / "library.zip").is_file() and (nvda_dir / "nvda.exe").is_file():
		with zipfile.ZipFile(nvda_dir / "library.zip") as archive:
			zip_mods = {name.split("/")[0].removesuffix(".pyc") for name in archive.namelist()}
		pyds = {path.stem.split(".")[0] for path in nvda_dir.glob("*.pyd")}
		builtins = set(sys.builtin_module_names)
		available = zip_mods | pyds | builtins
		omitted = frozenset(m for m in sys.stdlib_module_names if m not in available)
		dlls = {path.name.lower() for path in nvda_dir.glob("*.dll")}
		return omitted, dlls, f"installed NVDA ({nvda_dir})", None
	dlls = {name.lower() for name in BASELINE_NVDA_RUNTIME_DLLS}
	return BASELINE_NVDA_OMITTED_STDLIB, dlls, "baseline NVDA 2026.x manifest", None


def check_runtime_compatibility(
	repo_root: Path,
	*,
	nvda_dir: Path | None = _NVDA_DEFAULT_DIR,
	addon_path: Path | None = None,
) -> CompatibilityReport:
	omitted_stdlib, nvda_dlls, runtime_source, nvda_version = _discover_nvda_omitted_stdlib(nvda_dir)
	plugin_root = repo_root / "addon/globalPlugins/accessibleLichess"
	vendor_packages = {
		p.name
		for p in (plugin_root / "vendor").iterdir()
		if p.is_dir() and not p.name.startswith("__")
	} if (plugin_root / "vendor").is_dir() else set()
	stdlib = sys.stdlib_module_names

	mandatory_missing: list[ImportRecord] = []
	optional_missing: list[ImportRecord] = []
	for py_file in sorted(plugin_root.rglob("*.py")):
		if "__pycache__" in py_file.parts:
			continue
		rel = py_file.relative_to(repo_root).as_posix()
		for rec in collect_imports(py_file.read_text(encoding="utf-8"), rel):
			mod = rec.module
			if (
				mod in omitted_stdlib
				or (mod in {"redb", "chess"} and mod not in vendor_packages)
				or (
					mod not in stdlib
					and mod not in _NVDA_RUNTIME_MODULES
					and mod not in vendor_packages
					and mod not in {"accessible_lichess", "nvda_integration"}
				)
			):
				if rec.optional:
					optional_missing.append(rec)
				else:
					mandatory_missing.append(rec)

	native_reports: list[NativeExtensionReport] = []
	for pyd_path in sorted(plugin_root.rglob("*.pyd")):
		rel = pyd_path.relative_to(repo_root).as_posix()
		machine, dlls = inspect_pe_imports(pyd_path)
		missing_dlls = tuple(
			dll
			for dll in dlls
			if not dll.lower().startswith(_WINDOWS_SYSTEM_DLL_PREFIXES) and dll.lower() not in nvda_dlls
		)
		native_reports.append(NativeExtensionReport(rel, machine, dlls, missing_dlls))

	addon_issues: list[str] = []
	if addon_path is not None and addon_path.is_file():
		with zipfile.ZipFile(addon_path) as archive:
			names = set(archive.namelist())
			if "globalPlugins/accessibleLichess/vendor/redb/redb.pyd" not in names:
				addon_issues.append("Built archive is missing globalPlugins/accessibleLichess/vendor/redb/redb.pyd")
			if "globalPlugins/accessibleLichess/vendor/redb/__init__.py" not in names:
				addon_issues.append("Built archive is missing globalPlugins/accessibleLichess/vendor/redb/__init__.py")
			if "globalPlugins/accessibleLichess/vendor/pytz/__init__.py" not in names:
				addon_issues.append("Built archive is missing globalPlugins/accessibleLichess/vendor/pytz/__init__.py")
			if "globalPlugins/accessibleLichess/vendor/pytz/zoneinfo/Asia/Kolkata" not in names:
				addon_issues.append("Built archive is missing bundled pytz timezone data files")
	elif not any(
		ext.path.endswith("vendor/redb/redb.pyd") for ext in native_reports
	):
		addon_issues.append("Source tree is missing vendored addon/globalPlugins/accessibleLichess/vendor/redb/redb.pyd")

	return CompatibilityReport(
		nvda_version=nvda_version,
		python_arch="win_amd64 (x86_64)",
		runtime_source=runtime_source,
		mandatory_missing=tuple(mandatory_missing),
		optional_missing=tuple(optional_missing),
		native_extensions=tuple(native_reports),
		addon_issues=tuple(addon_issues),
	)


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description="Validate ChessBeacon compatibility with NVDA's runtime.")
	parser.add_argument("--nvda-dir", type=Path, default=_NVDA_DEFAULT_DIR)
	parser.add_argument("--require-nvda", action="store_true", help="Fail if installed NVDA is absent.")
	parser.add_argument("--addon", type=Path, default=None, help="Optional .nvda-addon archive to verify.")
	args = parser.parse_args(argv)
	repo_root = Path(__file__).resolve().parents[1]
	if args.require_nvda and not (args.nvda_dir / "library.zip").is_file():
		print(f"NVDA runtime not found at {args.nvda_dir}", file=sys.stderr)
		return 2
	addon_path = args.addon
	if addon_path is None:
		matches = sorted(repo_root.glob("*.nvda-addon"))
		if len(matches) == 1:
			addon_path = matches[0]
	report = check_runtime_compatibility(repo_root, nvda_dir=args.nvda_dir, addon_path=addon_path)
	print(f"Runtime check source: {report.runtime_source}")
	for ext in report.native_extensions:
		print(f"  Native extension {ext.path}: machine=0x{ext.machine:04x}, dlls={list(ext.dll_imports)}")
		if ext.missing_dlls:
			print(f"    MISSING DLLs: {list(ext.missing_dlls)}", file=sys.stderr)
	for rec in report.optional_missing:
		print(f"  Optional/guarded unavailable import: {rec.path}:{rec.line} -> {rec.module} ({rec.reason})")
	for rec in report.mandatory_missing:
		print(f"  MANDATORY MISSING IMPORT: {rec.path}:{rec.line} -> {rec.module}", file=sys.stderr)
	for issue in report.addon_issues:
		print(f"  PACKAGE ISSUE: {issue}", file=sys.stderr)
	if not report.ok:
		return 1
	print("NVDA runtime compatibility check passed.")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
