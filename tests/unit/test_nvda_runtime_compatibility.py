from __future__ import annotations

import builtins
import importlib
from pathlib import Path

from scripts.check_nvda_runtime_compatibility import (
	BASELINE_NVDA_OMITTED_STDLIB,
	check_runtime_compatibility,
	collect_imports,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_nvda_runtime_compatibility_passes_for_repository() -> None:
	report = check_runtime_compatibility(REPO_ROOT)
	assert report.ok, f"Compatibility errors: mandatory={report.mandatory_missing}, issues={report.addon_issues}"
	assert any(ext.path.endswith("vendor/redb/redb.pyd") and ext.machine == 0x8664 for ext in report.native_extensions)
	assert all(r.module != "zoneinfo" for r in report.optional_missing)


def test_collect_imports_separates_mandatory_from_guarded_optional() -> None:
	sample = """
import sqlite3
try:
\timport optional_mod
except ModuleNotFoundError:
\toptional_mod = None
"""
	records = {r.module: r for r in collect_imports(sample, "sample.py")}
	assert records["sqlite3"].optional is False
	assert records["optional_mod"].optional is True
	assert "sqlite3" in BASELINE_NVDA_OMITTED_STDLIB
	assert "zoneinfo" in BASELINE_NVDA_OMITTED_STDLIB


def test_persistent_store_module_import_does_not_import_redb_or_sqlite3(monkeypatch) -> None:
	real_import = builtins.__import__

	def guarded_import(name, *args, **kwargs):
		top = name.split(".")[0]
		if top in {"sqlite3", "redb"}:
			raise ModuleNotFoundError(f"blocked {top}")
		return real_import(name, *args, **kwargs)

	monkeypatch.setattr(builtins, "__import__", guarded_import)
	mod = importlib.reload(
		importlib.import_module("globalPlugins.accessibleLichess.accessible_lichess.lichess.persistent_store")
	)
	store = mod.PersistentLichessStore(REPO_ROOT / ".pytest_cache" / "ignored_fallback.redb")
	assert store.backend_kind == "memory"
	assert store.degraded_reason is not None
	store.close()
