"""Tests for EngineRegistry, EngineProfile, EngineSelectionService and cache identity."""

from __future__ import annotations

from pathlib import Path

import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	EngineCapabilities,
	EngineHealth,
	EngineInstallation,
	EngineOptionKind,
	EngineOptions,
	EngineOptionSpec,
	EnginePreset,
	EngineProfile,
	EngineRole,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.profiles import (
	apply_preset_to_profile,
	reset_profile_to_engine_defaults,
	reset_profile_to_recommended,
	validate_uci_option_value,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.registry import (
	DuplicateEngineError,
	EngineRegistry,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.selection import EngineSelectionService
from globalPlugins.accessibleLichess.accessible_lichess.engine.service import EngineService
from globalPlugins.accessibleLichess.accessible_lichess.engine.settings import EngineSettingsStore


class _MemoryConfig(dict):
	pass


def _make_config(path: str = "", threads: int = 2, hash_mb: int = 128) -> _MemoryConfig:
	return _MemoryConfig({
		"path": path,
		"threads": threads,
		"hashMb": hash_mb,
		"multipv": 3,
		"timeLimit": 2,
		"depthLimit": 0,
		"nodeLimit": 0,
		"pvLength": 12,
		"verbosity": "standard",
		"prefetch": False,
		"explorationStageSeconds": 10,
		"explorationOverallSeconds": 60,
	})


def test_registry_multiple_versions_defaults_and_safe_removal(tmp_path: Path):
	reg = EngineRegistry(tmp_path / "engines")
	sf19_dir = reg.managed_install_dir("stockfish", "19", "windows-x86-64")
	sf19_dir.mkdir(parents=True)
	sf19_exe = sf19_dir / "stockfish.exe"
	sf19_exe.write_bytes(b"sf19")

	sf18_dir = reg.managed_install_dir("stockfish", "18", "windows-x86-64")
	sf18_dir.mkdir(parents=True)
	sf18_exe = sf18_dir / "stockfish.exe"
	sf18_exe.write_bytes(b"sf18")

	ext_exe = tmp_path / "external" / "lc0.exe"
	ext_exe.parent.mkdir(parents=True)
	ext_exe.write_bytes(b"lc0")

	i19 = EngineInstallation(
		installation_id="sf-19",
		family_id="stockfish",
		provider_id="stockfish",
		display_name="Stockfish 19",
		version="19",
		executable_path=str(sf19_exe),
		platform="windows",
		architecture="x86_64",
		managed=True,
		health=EngineHealth.READY,
		install_dir=str(sf19_dir),
	)
	i18 = EngineInstallation(
		installation_id="sf-18",
		family_id="stockfish",
		provider_id="stockfish",
		display_name="Stockfish 18",
		version="18",
		executable_path=str(sf18_exe),
		platform="windows",
		architecture="x86_64",
		managed=True,
		health=EngineHealth.READY,
		install_dir=str(sf18_dir),
	)
	iext = EngineInstallation(
		installation_id="ext-lc0",
		family_id="custom",
		provider_id=None,
		display_name="Leela Chess Zero",
		version=None,
		executable_path=str(ext_exe),
		platform="windows",
		architecture="x86_64",
		managed=False,
		health=EngineHealth.READY,
	)

	reg.register_installation(i19)
	reg.register_installation(i18)
	reg.register_installation(iext)
	with pytest.raises(DuplicateEngineError):
		reg.register_installation(
			EngineInstallation(
				installation_id="dup",
				family_id="custom",
				provider_id=None,
				display_name="Dup",
				version=None,
				executable_path=str(ext_exe),
				platform="windows",
				architecture="x86_64",
				managed=False,
			)
		)

	reg.set_default(EngineRole.ANALYSIS, "sf-19")
	reg.set_default(EngineRole.OPPONENT, "sf-18")

	# Reload from disk
	reg2 = EngineRegistry(tmp_path / "engines")
	assert len(reg2.list_installations()) == 3
	assert reg2.default_id(EngineRole.ANALYSIS) == "sf-19"
	assert reg2.default_id(EngineRole.OPPONENT) == "sf-18"

	# Removing external engine preserves its executable on disk
	reg2.remove_installation("ext-lc0")
	assert ext_exe.exists()

	# Removing managed engine deletes its managed directory
	reg2.remove_installation("sf-18")
	assert not sf18_dir.exists()
	assert reg2.default_id(EngineRole.OPPONENT) is None
	assert reg2.default_id(EngineRole.ANALYSIS) == "sf-19"


def test_registry_corrupt_recovery_and_reconcile(tmp_path: Path):
	root = tmp_path / "engines"
	root.mkdir(parents=True)
	(root / "registry.json").write_text("{corrupt json", encoding="utf-8")
	stale_stage = root / "staging" / "abandoned"
	stale_stage.mkdir(parents=True)
	(stale_stage / "temp.bin").write_bytes(b"123")

	reg = EngineRegistry(root)
	assert reg.corrupt_recovered is True
	assert list(root.glob("registry.json.corrupt.*"))
	reg.reconcile()
	assert not stale_stage.exists()


def test_legacy_migration_is_idempotent_and_preserves_settings(tmp_path: Path):
	legacy_exe = tmp_path / "old_stockfish.exe"
	legacy_exe.write_bytes(b"sf")
	cfg = _make_config(path=str(legacy_exe), threads=3, hash_mb=256)
	store = EngineSettingsStore(cfg)
	reg = EngineRegistry(tmp_path / "engines")
	selection = EngineSelectionService(reg, store)

	migrated = selection.migrate_legacy_settings()
	assert migrated is not None
	assert migrated.managed is False
	assert reg.default_id(EngineRole.ANALYSIS) == migrated.installation_id
	assert reg.default_id(EngineRole.OPPONENT) == migrated.installation_id
	profile = reg.get_profile(migrated.installation_id)
	assert profile.threads == 3
	assert profile.hash_mb == 256

	# Second migration does nothing and never duplicates
	assert selection.migrate_legacy_settings() is None
	assert len(reg.list_installations()) == 1


def test_profiles_presets_and_option_validation():
	caps = EngineCapabilities(
		advertised_options=frozenset({"Threads", "Hash", "UCI_ShowWDL", "EvalFile", "Style"}),
		unsupported_requested=frozenset(),
		multipv_supported=True,
		option_specs=(
			EngineOptionSpec("Threads", EngineOptionKind.SPIN, default=1, minimum=1, maximum=4),
			EngineOptionSpec("Hash", EngineOptionKind.SPIN, default=16, minimum=1, maximum=512),
			EngineOptionSpec("UCI_ShowWDL", EngineOptionKind.CHECK, default=False),
			EngineOptionSpec("Style", EngineOptionKind.COMBO, default="Normal", choices=("Solid", "Normal", "Risky")),
			EngineOptionSpec("EvalFile", EngineOptionKind.STRING, default="nn.nnue"),
		),
	)
	base = EngineProfile(installation_id="sf-19")
	perf = apply_preset_to_profile(base, EnginePreset.PERFORMANCE, caps, cpu_count=16)
	assert perf.threads == 4  # clamped to engine max 4
	assert perf.hash_mb == 256

	rec = reset_profile_to_recommended("sf-19", caps, cpu_count=8)
	assert rec.threads == 2
	assert rec.hash_mb == 64

	eng = reset_profile_to_engine_defaults("sf-19", caps)
	assert eng.threads == 1
	assert eng.hash_mb == 16

	assert validate_uci_option_value(caps.option_spec("UCI_ShowWDL"), True) is True
	assert validate_uci_option_value(caps.option_spec("Style"), "Risky") == "Risky"
	with pytest.raises(ValueError):
		validate_uci_option_value(caps.option_spec("Style"), "Invalid")


def test_cache_key_distinguishes_identity_fingerprint_and_uci_options():
	board = chess.Board()
	o1 = EngineOptions(
		path="C:/engines/sf.exe",
		installation_id="sf-19",
		version="19",
		executable_fingerprint="aaa",
		uci_options=(("UCI_ShowWDL", True),),
	)
	o2 = EngineOptions(
		path="C:/engines/sf.exe",
		installation_id="sf-19",
		version="19",
		executable_fingerprint="bbb",
		uci_options=(("UCI_ShowWDL", True),),
	)
	o3 = EngineOptions(
		path="C:/engines/sf.exe",
		installation_id="sf-19",
		version="19",
		executable_fingerprint="aaa",
		uci_options=(("UCI_ShowWDL", False),),
	)
	k1 = EngineService._cache_key(board, o1)
	k2 = EngineService._cache_key(board, o2)
	k3 = EngineService._cache_key(board, o3)
	assert k1 != k2
	assert k1 != k3
