"""Bounded UCI engine validation, fingerprinting and capability discovery."""

from __future__ import annotations

import hashlib
import logging
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import chess
import chess.engine

from ..policies.capabilities import PolicyError
from .models import (
	EngineCapabilities,
	EngineOptionKind,
	EngineOptionSpec,
	EngineValidationResult,
)

log = logging.getLogger(__name__)

_APP_MANAGED_UCI_OPTIONS: frozenset[str] = frozenset({
	"UCI_AnalyseMode",
	"UCI_LimitStrength",
	"UCI_Elo",
	"Skill Level",
	"MultiPV",
	"Ponder",
	"UCI_Chess960",
	"UCI_Opponent",
})


def _default_uci_factory(command: str, *, timeout: float) -> Any:
	popen_options: dict[str, Any] = {}
	if sys.platform == "win32":
		popen_options["creationflags"] = subprocess.CREATE_NO_WINDOW
	return chess.engine.SimpleEngine.popen_uci(command, timeout=timeout, **popen_options)


def compute_executable_fingerprint(path: Path) -> str:
	"""Return the SHA-256 hex digest of an engine executable."""
	digest = hashlib.sha256()
	with open(path, "rb") as handle:
		while True:
			chunk = handle.read(65536)
			if not chunk:
				break
			digest.update(chunk)
	return digest.hexdigest()


def _parse_option_kind(raw_type: object) -> EngineOptionKind:
	value = str(raw_type or "").strip().lower()
	for kind in EngineOptionKind:
		if kind.value == value:
			return kind
	return EngineOptionKind.STRING


def capabilities_from_uci_options(
	options_map: Mapping[str, Any],
	*,
	unsupported_requested: frozenset[str] = frozenset(),
) -> EngineCapabilities:
	"""Build rich :class:`EngineCapabilities` from python-chess ``engine.options``."""
	specs: list[EngineOptionSpec] = []
	for name, option in options_map.items():
		kind = _parse_option_kind(getattr(option, "type", "string"))
		default = getattr(option, "default", None)
		minimum = getattr(option, "min", None)
		maximum = getattr(option, "max", None)
		raw_var = getattr(option, "var", None)
		choices = tuple(str(item) for item in raw_var) if raw_var else ()
		specs.append(
			EngineOptionSpec(
				name=str(name),
				kind=kind,
				default=default,
				minimum=int(minimum) if isinstance(minimum, int) else None,
				maximum=int(maximum) if isinstance(maximum, int) else None,
				choices=choices,
				managed_by_app=str(name) in _APP_MANAGED_UCI_OPTIONS,
			)
		)
	specs.sort(key=lambda item: item.name.casefold())
	advertised = frozenset(str(name) for name in options_map)
	return EngineCapabilities(
		advertised_options=advertised,
		unsupported_requested=unsupported_requested,
		multipv_supported="MultiPV" in advertised,
		option_specs=tuple(specs),
	)


def _friendly_validation_error(error: Exception) -> tuple[str, str]:
	if isinstance(error, TimeoutError):
		return (
			"The engine did not respond in time during startup.",
			"uci_timeout",
		)
	if isinstance(error, OSError):
		winerror = getattr(error, "winerror", None)
		if winerror in {193, 216}:
			return (
				("This engine executable is not compatible with this Windows architecture. "
				"Try another compatible build."),
				"incompatible_binary",
			)
		return (
			"The engine could not start on this computer. Try another compatible build.",
			"startup_failed",
		)
	return (
		"The selected executable did not complete the UCI handshake.",
		"uci_handshake_failed",
	)


def validate_uci_engine(
	executable_path: Path | str,
	*,
	engine_factory: Callable[..., Any] | None = None,
	startup_timeout: float = 10.0,
	authorize_probe: Callable[[], None] | None = None,
	authorize_search: Callable[[], None] | None = None,
	allow_search_test: bool = False,
	display_name: str | None = None,
) -> EngineValidationResult:
	"""Validate a UCI executable with bounded startup, handshake and clean teardown."""
	path = Path(executable_path)
	if not path.exists() or not path.is_file():
		return EngineValidationResult(
			ok=False,
			error="The engine executable could not be found.",
			reason_code="missing_executable",
		)
	try:
		fingerprint = compute_executable_fingerprint(path)
	except OSError:
		return EngineValidationResult(
			ok=False,
			error="The engine executable could not be read.",
			reason_code="unreadable_executable",
		)

	if authorize_probe is not None:
		try:
			authorize_probe()
		except PolicyError:
			return EngineValidationResult(
				ok=True,
				deferred=True,
				fingerprint=fingerprint,
				reason_code="validation_deferred_by_policy",
			)

	engine: Any | None = None
	try:
		factory = engine_factory or _default_uci_factory
		engine = factory(str(path), timeout=startup_timeout)
		engine.ping()
		engine_id = getattr(engine, "id", {}) or {}
		uci_name = str(engine_id.get("name")).strip() if engine_id.get("name") else None
		uci_author = str(engine_id.get("author")).strip() if engine_id.get("author") else None
		capabilities = capabilities_from_uci_options(getattr(engine, "options", {}) or {})
		if allow_search_test:
			can_search = True
			if authorize_search is not None:
				try:
					authorize_search()
				except PolicyError:
					can_search = False
			if can_search:
				engine.analyse(chess.Board(), chess.engine.Limit(time=0.05))
		return EngineValidationResult(
			ok=True,
			deferred=False,
			uci_name=uci_name,
			uci_author=uci_author,
			capabilities=capabilities,
			fingerprint=fingerprint,
		)
	except (OSError, TimeoutError, ValueError, RuntimeError, chess.engine.EngineError) as error:
		label = display_name or path.name
		log.warning("UCI validation failed for %s: %s", label, type(error).__name__)
		message, code = _friendly_validation_error(error)
		return EngineValidationResult(
			ok=False,
			fingerprint=fingerprint,
			error=message,
			reason_code=code,
		)
	finally:
		if engine is not None:
			try:
				engine.quit()
			except (OSError, TimeoutError, RuntimeError, chess.engine.EngineError):
				try:
					engine.close()
				except (OSError, TimeoutError, RuntimeError, chess.engine.EngineError):
					log.debug("Failed to close validation engine cleanly", exc_info=True)
