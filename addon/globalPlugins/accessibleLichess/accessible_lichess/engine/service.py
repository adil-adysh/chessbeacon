from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass, replace
from typing import Any

import chess
import chess.engine

from ..policies.capabilities import PolicyError
from .configuration import EngineConfigurationError, validate_engine_options
from .models import (
	AnalysisResult,
	AnalysisStatus,
	EngineCapabilities,
	EngineDifficulty,
	EngineErrorInfo,
	EngineOptions,
	OpponentMoveResult,
	Variation,
)
from .settings import (
	prefetch_block_reason,
	resolve_analysis_search,
	resolve_opponent_search,
)
from .validation import capabilities_from_uci_options

log = logging.getLogger(__name__)
_CACHE_CAPACITY = 128
_MAX_SUBSCRIBERS = 32
_PROVISIONAL_UPDATE_INTERVAL_SECONDS = 0.4
_MAX_PROVISIONAL_UPDATES = 6
_ENGINE_OPTIONS = {"Threads": "threads", "Hash": "hash_mb"}
_STRENGTH_OPTIONS = ("UCI_LimitStrength", "UCI_Elo", "Skill Level")


def _default_engine_factory(command: str, *, timeout: float) -> Any:
	"""Start UCI engines without opening a console window on Windows."""
	popen_options = {}
	if sys.platform == "win32":
		popen_options["creationflags"] = subprocess.CREATE_NO_WINDOW
	return chess.engine.SimpleEngine.popen_uci(command, timeout=timeout, **popen_options)


@dataclass
class _AnalysisSubscribers:
	search_id: str
	fen: str
	key: tuple
	callbacks: dict[str, tuple[str, Callable[[AnalysisResult], None]]]


class EngineService:
	"""Owns one external UCI process and serializes its lifecycle off the UI thread."""

	def __init__(
		self,
		*,
		engine_factory: Callable[..., Any] = _default_engine_factory,
		startup_timeout: float = 10.0,
		shutdown_timeout: float = 2.0,
		max_search_seconds: float = 600.0,
		authorize: Callable[[], None] | None = None,
		authorize_opponent: Callable[[], None] | None = None,
	):
		self._engine_factory = engine_factory
		self._startup_timeout = startup_timeout
		self._shutdown_timeout = shutdown_timeout
		self._max_search_seconds = max_search_seconds
		self._authorize = authorize
		self._authorize_opponent = authorize_opponent
		self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ChessBeaconEngine")
		self._lock = threading.RLock()
		self._engine: Any | None = None
		self._closing_engine: Any | None = None
		self._engine_path: str | None = None
		self._engine_identity: tuple[str | None, str | None, str | None] | None = None
		self._analysis: Any | None = None
		self._opponent_stop: Callable[[], None] | None = None
		self._active_search_id: str | None = None
		self._latest_analysis_id: str | None = None
		self._latest_analysis_future: Future[None] | None = None
		self._subscribers: _AnalysisSubscribers | None = None
		self._cancelled_searches: set[str] = set()
		self._status = AnalysisStatus.NOT_CONFIGURED
		self._options: EngineOptions | None = None
		self._shutdown = False
		self._cache: OrderedDict[tuple, AnalysisResult] = OrderedDict()
		self._cache_hits = 0
		self._cache_misses = 0
		self._strength_active = False
		self._strength_defaults: dict[str, object] = {}
		self._unsupported_requested: set[str] = set()

	def configure_engine(self, options: EngineOptions) -> Future[None]:
		self._require_authorized()
		validated = validate_engine_options(options)
		if validated.path is None:
			raise EngineConfigurationError("Choose a UCI engine executable first")
		self.stop_analysis()
		with self._lock:
			if self._shutdown:
				raise RuntimeError("Engine service is shut down")
			self._options = validated
			return self._executor.submit(self._ensure_engine, validated)

	def start_analysis(
		self,
		fen: str | chess.Board,
		options: EngineOptions | None = None,
		*,
		position_id: str,
		callback: Callable[[AnalysisResult], None] | None = None,
		use_cache: bool = False,
		request_current: Callable[[], bool] | None = None,
		only_if_idle: bool = False,
		progressive: bool = False,
	) -> str | None:
		self._require_authorized()
		search_id = uuid.uuid4().hex
		try:
			if isinstance(fen, chess.Board):
				board = fen.copy(stack=True)
				fen = board.fen()
			else:
				board = chess.Board(fen)
			if not board.is_valid():
				raise ValueError("Position is not a valid chess position")
		except (TypeError, ValueError) as error:
			result = self._error_result(fen, search_id, position_id, "invalid_position", str(error))
			self._deliver(callback, result)
			return search_id
		queued_group = None
		shutdown_rejected = False
		with self._lock:
			if only_if_idle and (
				options is None or self._shutdown or self._active_search_id is not None
				or self._engine is None or self._engine_identity != (options.path, options.installation_id, options.executable_fingerprint)
				or self._cache_key(board, options) in self._cache
			):
				return None
			if self._shutdown:
				shutdown_rejected = True
			else:
				selected_options = options or self._options
				share_key = (
					self._cache_key(board, selected_options)
					if use_cache and not only_if_idle
					and request_current is None and selected_options is not None
					else None
				)
				subscribers = self._subscribers
				if (
					share_key is not None and callback is not None and subscribers is not None
					and subscribers.search_id == self._active_search_id and subscribers.key == share_key
					and subscribers.search_id not in self._cancelled_searches
				):
					if len(subscribers.callbacks) >= _MAX_SUBSCRIBERS:
						raise ValueError("Too many callers are waiting for this engine search")
					subscribers.callbacks[search_id] = (position_id, callback)
					return search_id
				if not only_if_idle:
					self.stop_analysis()
				if self._latest_analysis_future is not None and self._latest_analysis_future.cancel():
					if self._latest_analysis_id is not None:
						self._cancelled_searches.discard(self._latest_analysis_id)
					queued_group = subscribers
				self._subscribers = None
				if share_key is not None and callback is not None:
					group = _AnalysisSubscribers(search_id, fen, share_key, {search_id: (position_id, callback)})
					self._subscribers = group
					callback = lambda result: self._deliver_subscribers(group, result)
				self._active_search_id = search_id
				self._latest_analysis_id = search_id
				self._status = AnalysisStatus.STARTING
				try:
					self._latest_analysis_future = self._executor.submit(
						self._run_analysis, board, fen, selected_options, search_id, position_id,
						callback, use_cache, request_current, progressive,
					)
				except RuntimeError:
					self._active_search_id = None
					self._status = AnalysisStatus.ERROR
					rejected = True
				else:
					rejected = False
		if shutdown_rejected:
			self._deliver(
				callback,
				self._error_result(fen, search_id, position_id, "shutdown", "Engine service is shut down"),
			)
			return search_id
		if queued_group is not None:
			self._deliver_subscribers(queued_group, AnalysisResult(
				queued_group.fen, queued_group.search_id, "", None, 0, None, (), AnalysisStatus.CANCELLED,
			))
		if rejected:
			self._deliver(
				callback,
				self._error_result(fen, search_id, position_id, "shutdown", "Engine service is shutting down"),
			)
		return search_id

	def try_prefetch(
		self, board: chess.Board, options: EngineOptions, *,
		position_id: str, request_current: Callable[[], bool],
		callback: Callable[[AnalysisResult], None] | None = None,
	) -> str | None:
		"""Warm one eligible cache entry only when the existing engine is idle."""
		if not request_current() or prefetch_block_reason(options) is not None:
			return None
		options = validate_engine_options(options)
		if self._cache_key(board, options) is None:
			return None
		return self.start_analysis(
			board, options, position_id=position_id, callback=callback, use_cache=True,
			request_current=request_current, only_if_idle=True,
		)

	def try_prefetch_positions(
		self,
		positions: tuple[tuple[chess.Board, str], ...],
		options: EngineOptions,
		*,
		request_current: Callable[[], bool],
	) -> str | None:
		"""Warm eligible positions one at a time while the owning target remains current.

		Each follow-up is scheduled only after the previous prefetch completes and
		the engine is idle. A foreground request naturally ends the sequence.
		"""
		if not options.prefetch or prefetch_block_reason(options) is not None or not positions:
			return None
		validated = validate_engine_options(options)
		prefetch_options = replace(validated, multipv=1, prefetch=False)
		unique: list[tuple[chess.Board, str]] = []
		seen: set[tuple] = set()
		for board, position_id in positions:
			if not isinstance(board, chess.Board) or not position_id:
				continue
			key = self._cache_key(board, prefetch_options)
			if key is None or key in seen:
				continue
			seen.add(key)
			unique.append((board.copy(stack=True), position_id))
		if not unique:
			return None

		def schedule(index: int) -> str | None:
			if index >= len(unique):
				return None
			try:
				if not request_current() or self.active_search_id is not None:
					return None
			except (PolicyError, RuntimeError, ValueError):
				return None
			board, position_id = unique[index]

			def next_after(result: AnalysisResult) -> None:
				if result.status is AnalysisStatus.COMPLETE:
					schedule(index + 1)

			search_id = self.try_prefetch(
				board,
				prefetch_options,
				position_id=position_id,
				request_current=request_current,
				callback=next_after,
			)
			# Already-cached entries can be skipped, but a foreground search must
			# stop the chain instead of making a queue of background work.
			if search_id is None and self.active_search_id is None:
				return schedule(index + 1)
			return search_id

		return schedule(0)

	def prefetch_completed_analysis(
		self,
		result: AnalysisResult,
		options: EngineOptions,
		*,
		request_current: Callable[[], bool],
		history_positions: tuple[tuple[chess.Board, str], ...] = (),
	) -> str | None:
		"""Warm adjacent history and the next two positions on the top engine line."""
		if result.status is not AnalysisStatus.COMPLETE or not result.variations:
			return None
		positions = list(history_positions)
		board = chess.Board(result.fen)
		for ply, uci in enumerate(result.variations[0].uci_moves[:2], start=1):
			try:
				board.push_uci(uci)
			except (ValueError, chess.IllegalMoveError):
				break
			if board.is_game_over(claim_draw=False):
				break
			# Ordinary requests are keyed by the displayed FEN. Drop the PV prefix
			# here so the prefetched key matches the later preview-position query.
			positions.append((chess.Board(board.fen()), f"{result.position_id}:pv:{ply}"))
		for rank, variation in enumerate(result.variations[1:], start=2):
			if not variation.uci_moves:
				continue
			candidate = chess.Board(result.fen)
			try:
				candidate.push_uci(variation.uci_moves[0])
			except (ValueError, chess.IllegalMoveError):
				continue
			if not candidate.is_game_over(claim_draw=False):
				positions.append((
					chess.Board(candidate.fen()), f"{result.position_id}:candidate:{rank}",
				))
		return self.try_prefetch_positions(
			tuple(positions), options, request_current=request_current,
		)

	def stop_analysis(self, search_id: str | None = None) -> bool:
		cancelled_subscriber = None
		with self._lock:
			analysis = self._analysis
			opponent_stop = self._opponent_stop
			active_search_id = self._active_search_id
			if active_search_id is None:
				return False
			group = self._subscribers
			if search_id is not None and group is not None and group.search_id == active_search_id:
				if search_id not in group.callbacks:
					return False
				if len(group.callbacks) > 1:
					position_id, callback = group.callbacks.pop(search_id)
					cancelled_subscriber = (
						callback, AnalysisResult(
							group.fen, search_id, position_id, None, 0, None, (), AnalysisStatus.CANCELLED,
						),
					)
				else:
					search_id = active_search_id
			if cancelled_subscriber is None:
				if search_id is not None and active_search_id != search_id:
					return False
				self._cancelled_searches.add(active_search_id)
				self._status = AnalysisStatus.STOPPING
		if cancelled_subscriber is not None:
			self._deliver(*cancelled_subscriber)
		elif analysis is not None:
			try:
				analysis.stop()
			except Exception:
				log.exception("Could not stop UCI analysis")
		elif opponent_stop is not None:
			try:
				opponent_stop()
			except Exception:
				log.exception("Could not stop UCI opponent move search")
		return True

	def _deliver_subscribers(self, group: _AnalysisSubscribers, result: AnalysisResult) -> None:
		with self._lock:
			callbacks = tuple(group.callbacks.items())
			if result.status is not AnalysisStatus.PROVISIONAL:
				group.callbacks.clear()
				if self._subscribers is group:
					self._subscribers = None
		for search_id, (position_id, callback) in callbacks:
			if result.status == AnalysisStatus.COMPLETE:
				try:
					self._require_authorized()
				except PolicyError as error:
					result = self._error_result(
						group.fen, group.search_id, position_id, "permission_denied", str(error),
					)
			self._deliver(callback, replace(result, search_id=search_id, position_id=position_id))

	def start_opponent_move(
		self,
		fen: str,
		options: EngineOptions,
		difficulty: EngineDifficulty,
		*,
		session_id: str,
		position_revision: int,
		callback: Callable[[OpponentMoveResult], None] | None = None,
	) -> str:
		request_id = uuid.uuid4().hex
		try:
			board = chess.Board(fen)
			if not board.is_valid():
				raise ValueError("Position is not a valid chess position")
			if board.is_game_over(claim_draw=False):
				raise ValueError("Game is already over")
			difficulty = EngineDifficulty(difficulty)
			validated = validate_engine_options(options)
			if validated.path is None:
				raise EngineConfigurationError("Choose a UCI engine executable first")
		except (TypeError, ValueError) as error:
			self._deliver_opponent(callback, OpponentMoveResult(
				session_id, request_id, position_revision, None, "Unavailable", str(error)
			))
			return request_id
		shutdown_rejected = False
		with self._lock:
			if self._shutdown:
				shutdown_rejected = True
			else:
				self.stop_analysis()
				self._latest_analysis_id = None
				self._active_search_id = request_id
				self._status = AnalysisStatus.STARTING
		if shutdown_rejected:
			self._deliver_opponent(
				callback,
				OpponentMoveResult(
					session_id, request_id, position_revision, None, "Unavailable", "Engine service is shut down"
				),
			)
			return request_id
		self._executor.submit(
			self._run_opponent_move,
			board,
			validated,
			difficulty,
			session_id,
			request_id,
			position_revision,
			callback,
		)
		return request_id

	def get_analysis_status(self) -> AnalysisStatus:
		with self._lock:
			return self._status

	@property
	def active_search_id(self) -> str | None:
		"""Identity of the search that currently owns the engine, if any."""
		with self._lock:
			return self._active_search_id

	def retire_engine(self, *, installation_id: str | None = None, path: str | None = None) -> Future[None] | None:
		"""Stop any matching active engine process so a removed or switched engine is retired."""
		with self._lock:
			if self._shutdown or self._engine is None:
				return None
			if installation_id is not None and self._engine_identity is not None:
				if self._engine_identity[1] != installation_id and self._engine_path != path:
					return None
			elif path is not None and self._engine_path != path:
				return None
		self.stop_analysis()
		with self._lock:
			if self._shutdown:
				return None
			self._status = AnalysisStatus.IDLE
			return self._executor.submit(self._close_engine)

	def shutdown(self, timeout: float | None = None) -> None:
		with self._lock:
			if self._shutdown:
				return
			self._shutdown = True
			self._status = AnalysisStatus.SHUTDOWN
			active_search_id = self._active_search_id
			if active_search_id is not None:
				self._cancelled_searches.add(active_search_id)
				self._status = AnalysisStatus.SHUTDOWN
				analysis = self._analysis
			else:
				analysis = None
			try:
				cleanup = self._executor.submit(self._close_engine)
			except RuntimeError:
				cleanup = None
		if analysis is not None:
			self._stop_handle(analysis)
		try:
			if cleanup is not None:
				cleanup.result(timeout=self._shutdown_timeout if timeout is None else timeout)
		except TimeoutError:
			with self._lock:
				engine = self._engine or self._closing_engine
			if engine is not None:
				try:
					engine.close()
				except Exception:
					log.exception("Could not force-close UCI engine after shutdown timeout")
				self._wait_for_engine_exit(engine, self._shutdown_timeout)
		if cleanup is None:
			with self._lock:
				engine = self._engine or self._closing_engine
			if engine is not None:
				try:
					engine.close()
				except Exception:
					log.exception("Could not close UCI engine transport during shutdown")
				self._wait_for_engine_exit(engine, self._shutdown_timeout)
		self._executor.shutdown(wait=False, cancel_futures=True)

	def _require_authorized(self) -> None:
		if self._authorize is None:
			raise PolicyError("Engine access requires an explicit fair-play authorization guard")
		self._authorize()

	def _require_opponent_authorized(self) -> None:
		if self._authorize_opponent is None:
			raise PolicyError("Engine-opponent access requires an explicit offline-game authorization guard")
		self._authorize_opponent()

	def _ensure_engine(self, options: EngineOptions, *, opponent: bool = False) -> None:
		authorize = self._require_opponent_authorized if opponent else self._require_authorized
		authorize()
		target_identity = (options.path, options.installation_id, options.executable_fingerprint)
		with self._lock:
			if self._engine is not None and self._engine_identity == target_identity:
				engine = self._engine
			else:
				engine = None
		if engine is not None:
			self._configure_options(engine, options)
			if not opponent:
				self._reset_analysis_strength(engine)
			return
		self._close_engine()
		assert options.path is not None
		engine = self._engine_factory(options.path, timeout=self._startup_timeout)
		try:
			engine.ping()
			with self._lock:
				self._unsupported_requested.clear()
			self._record_strength_defaults(engine)
			self._configure_options(engine, options)
			if not opponent:
				self._reset_analysis_strength(engine)
			authorize()
		except Exception:
			try:
				engine.close()
			except Exception:
				log.exception("Could not close UCI engine after initialization failure")
			self._wait_for_engine_exit(engine, self._shutdown_timeout)
			raise
		with self._lock:
			shutting_down = self._shutdown
			if not shutting_down:
				self._engine = engine
				self._engine_path = options.path
				self._engine_identity = target_identity
				self._options = options
				if self._active_search_id is None:
					self._status = AnalysisStatus.IDLE
		if shutting_down:
			try:
				engine.quit()
			finally:
				engine.close()
				self._wait_for_engine_exit(engine, self._shutdown_timeout)

	def _configure_options(self, engine: Any, options: EngineOptions) -> None:
		configured = {}
		for name, field in _ENGINE_OPTIONS.items():
			if name not in engine.options:
				with self._lock:
					self._unsupported_requested.add(name)
				log.info("UCI engine does not advertise %s; the preference is not applied", name)
				continue
			value = getattr(options, field)
			advertised = engine.options[name]
			minimum = getattr(advertised, "min", None)
			maximum = getattr(advertised, "max", None)
			if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
				raise EngineConfigurationError(
					f"Engine option {name} must be between {minimum or 'its minimum'} "
					f"and {maximum or 'its maximum'}"
				)
			configured[name] = value
		for opt_name, opt_val in options.uci_options:
			if opt_name in _ENGINE_OPTIONS or opt_name in _STRENGTH_OPTIONS or opt_name == "MultiPV":
				continue
			if opt_name not in engine.options:
				with self._lock:
					self._unsupported_requested.add(opt_name)
				log.info("UCI engine does not advertise %s; the preference is not applied", opt_name)
				continue
			configured[opt_name] = opt_val
		if configured:
			engine.configure(configured)

	def _record_strength_defaults(self, engine: Any) -> None:
		defaults = {}
		for name in _STRENGTH_OPTIONS:
			option = engine.options.get(name)
			if option is not None and hasattr(option, "default"):
				defaults[name] = option.default
		self._strength_defaults = defaults

	def _reset_analysis_strength(self, engine: Any) -> None:
		"""Restore unrestricted strength before ordinary analysis on a reused process."""
		if not self._strength_active:
			return
		values = {}
		limit_option = engine.options.get("UCI_LimitStrength")
		if limit_option is not None:
			default = self._strength_defaults.get("UCI_LimitStrength", False)
			values["UCI_LimitStrength"] = default if isinstance(default, bool) else False
		skill_option = engine.options.get("Skill Level")
		if skill_option is not None:
			default = self._strength_defaults.get("Skill Level")
			if default is None:
				default = getattr(skill_option, "max", 20)
			values["Skill Level"] = default
		elo_option = engine.options.get("UCI_Elo")
		if elo_option is not None and "UCI_Elo" in self._strength_defaults:
			values["UCI_Elo"] = self._strength_defaults["UCI_Elo"]
		if values:
			engine.configure(values)
		self._strength_active = False
		log.info("Restored unrestricted UCI engine strength before analysis")

	def capabilities(self) -> EngineCapabilities | None:
		"""Return the live engine's advertised options, or ``None`` before startup."""
		with self._lock:
			engine = self._engine
			if engine is None:
				return None
			return capabilities_from_uci_options(
				engine.options,
				unsupported_requested=frozenset(self._unsupported_requested),
			)

	def cache_counts(self) -> tuple[int, int, int]:
		"""Return cumulative hits, misses and current entry count."""
		with self._lock:
			return self._cache_hits, self._cache_misses, len(self._cache)

	@staticmethod
	def _cache_key(board: chess.Board, options: EngineOptions, *, strength_profile: str = "analysis") -> tuple | None:
		# Keep history in the key and bound its size independently of entry count.
		if len(board.move_stack) > 512:
			return None
		return (
			type(board), board.chess960, board.fen(en_passant="fen"),
			board.root().fen(en_passant="fen"), tuple(move.uci() for move in board.move_stack),
			replace(options, prefetch=False, verbosity="standard"),
			strength_profile,
		)

	def _run_analysis(
		self,
		board: chess.Board,
		fen: str,
		options: EngineOptions | None,
		search_id: str,
		position_id: str,
		callback: Callable[[AnalysisResult], None] | None,
		use_cache: bool,
		request_current: Callable[[], bool] | None,
		progressive: bool,
	) -> None:
		started = time.monotonic()
		timed_out = threading.Event()
		try:
			with self._lock:
				if search_id != self._active_search_id:
					self._cancelled_searches.discard(search_id)
					return
			self._require_authorized()
			with self._lock:
				if search_id != self._active_search_id:
					self._cancelled_searches.discard(search_id)
					return
				cancelled_before_start = search_id in self._cancelled_searches
			if cancelled_before_start:
				self._finish_cancelled(fen, search_id, position_id, callback, started)
				return
			if request_current is not None and not request_current():
				self._finish_cancelled(fen, search_id, position_id, callback, started)
				return
			if options is None:
				raise EngineConfigurationError("Choose a UCI engine executable first")
			options = validate_engine_options(options)
			if options.path is None:
				raise EngineConfigurationError("Choose a UCI engine executable first")
			cache_key = self._cache_key(board, options) if use_cache else None
			if cache_key is not None:
				with self._lock:
					cached = self._cache.get(cache_key) if self._engine_path == options.path else None
					if cached is None:
						self._cache_misses += 1
				if cached is not None:
					self._require_authorized()
					if request_current is not None and not request_current():
						self._finish_cancelled(fen, search_id, position_id, callback, started)
						return
					with self._lock:
						if self._shutdown or search_id != self._active_search_id:
							self._cancelled_searches.discard(search_id)
							return
						cancelled = search_id in self._cancelled_searches
						if not cancelled:
							self._cache_hits += 1
							self._cache.move_to_end(cache_key)
							self._active_search_id = None
							self._status = AnalysisStatus.COMPLETE
					if cancelled:
						self._finish_cancelled(fen, search_id, position_id, callback, started)
						return
					self._deliver_authorized(callback, replace(
						cached, search_id=search_id, position_id=position_id, cache_hit=True,
						elapsed_ms=round((time.monotonic() - started) * 1000),
					))
					return
			self._ensure_engine(options)
			self._require_authorized()
			limits = resolve_analysis_search(options, max_seconds=self._max_search_seconds)
			with self._lock:
				engine = self._engine
				if search_id != self._active_search_id:
					return
				if search_id in self._cancelled_searches:
					cancelled_during_startup = True
				else:
					cancelled_during_startup = False
				if engine is None:
					raise RuntimeError("UCI engine failed to start")
				if not cancelled_during_startup:
					multipv = self._supported_multipv(engine, limits.multipv)
					self._status = AnalysisStatus.ANALYZING
			if cancelled_during_startup:
				self._finish_cancelled(fen, search_id, position_id, callback, started)
				return
			if request_current is not None and not request_current():
				self._finish_cancelled(fen, search_id, position_id, callback, started)
				return
			limit = chess.engine.Limit(time=limits.time, depth=limits.depth, nodes=limits.nodes)
			analysis = engine.analysis(board, limit, multipv=multipv)
			with self._lock:
				self._analysis = analysis
				cancelled_after_creation = (
					search_id != self._active_search_id or search_id in self._cancelled_searches
				)
			if cancelled_after_creation:
				self._stop_handle(analysis)
			wait_finished = threading.Event()
			watchdog = threading.Timer(
				self._max_search_seconds,
				self._stop_handle_at_deadline,
				args=(analysis, engine, wait_finished, timed_out),
			)
			watchdog.daemon = True
			watchdog.start()
			if request_current is not None:
				threading.Thread(
					target=self._watch_request,
					args=(search_id, request_current, wait_finished),
					name="ChessBeaconSearchGuard",
					daemon=True,
				).start()
			try:
				if progressive and callback is not None and hasattr(analysis, "__iter__"):
					last_provisional_at = float("-inf")
					last_provisional_depth = 0
					provisional_count = 0
					for info in analysis:
						if info.get("multipv", 1) != 1 or not isinstance(info.get("depth"), int):
							continue
						if info["depth"] < 4 or "score" not in info or not info.get("pv"):
							continue
						if provisional_count >= _MAX_PROVISIONAL_UPDATES:
							continue
						now = time.monotonic()
						if (
							provisional_count
							and now - last_provisional_at < _PROVISIONAL_UPDATE_INTERVAL_SECONDS
							and info["depth"] - last_provisional_depth < 2
						):
							continue
						variation = self._make_variation(board, info, 1, limits.pv_length)
						if variation is None or not variation.uci_moves:
							continue
						if request_current is not None and not request_current():
							break
						self._require_authorized()
						with self._lock:
							current = (
								not self._shutdown and search_id == self._active_search_id
								and search_id not in self._cancelled_searches
							)
						if current:
							self._deliver(callback, AnalysisResult(
								fen, search_id, position_id, variation.depth,
								round((time.monotonic() - started) * 1000), info.get("nodes"),
								(variation,), AnalysisStatus.PROVISIONAL,
							))
							last_provisional_at = now
							last_provisional_depth = info["depth"]
							provisional_count += 1
				analysis.wait()
			finally:
				wait_finished.set()
				watchdog.cancel()
			if timed_out.is_set():
				raise TimeoutError(f"Engine search exceeded {self._max_search_seconds:g} seconds")
			if request_current is not None and not request_current():
				with self._lock:
					if self._analysis is analysis:
						self._analysis = None
				self._finish_cancelled(fen, search_id, position_id, callback, started)
				return
			infos = analysis.multipv
			variations = tuple(
				variation
				for rank, info in enumerate(infos[: limits.multipv], start=1)
				if (variation := self._make_variation(board, info, rank, limits.pv_length)) is not None
			)
			try:
				self._require_authorized()
			except PolicyError:
				with self._lock:
					cancelled = search_id in self._cancelled_searches
				if not cancelled:
					raise
			with self._lock:
				cancelled = search_id in self._cancelled_searches
				self._cancelled_searches.discard(search_id)
				was_active = search_id == self._active_search_id
				if self._analysis is analysis:
					self._analysis = None
				if was_active:
					self._active_search_id = None
					self._status = AnalysisStatus.CANCELLED if cancelled else AnalysisStatus.COMPLETE
			if cancelled:
				self._finish_cancelled(fen, search_id, position_id, callback, started)
				return
			if not was_active:
				return
			result = AnalysisResult(
				fen=fen,
				search_id=search_id,
				position_id=position_id,
				depth=max((variation.depth or 0 for variation in variations), default=0) or None,
				elapsed_ms=round((time.monotonic() - started) * 1000),
				nodes=next((info["nodes"] for info in infos if isinstance(info.get("nodes"), int)), None),
				variations=variations,
				status=AnalysisStatus.COMPLETE,
			)
			cache_current = request_current is None or request_current()
			if cache_current and cache_key is not None and len(variations) == limits.multipv:
				with self._lock:
					if not self._shutdown and self._engine is engine:
						self._cache[cache_key] = result
						self._cache.move_to_end(cache_key)
						if len(self._cache) > _CACHE_CAPACITY:
							self._cache.popitem(last=False)
			self._deliver_authorized(callback, result)
		except Exception as error:
			log.exception("UCI engine analysis failed")
			with self._lock:
				if self._analysis is not None and self._active_search_id == search_id:
					self._analysis = None
				if search_id == self._active_search_id:
					self._active_search_id = None
					self._status = AnalysisStatus.ERROR
			if not isinstance(error, EngineConfigurationError):
				self._close_engine()
			code = (
				"invalid_configuration"
				if isinstance(error, EngineConfigurationError)
				else "search_timeout"
				if timed_out.is_set()
				else "engine_error"
			)
			self._deliver(callback, self._error_result(fen, search_id, position_id, code, str(error), started))

	def _watch_request(
		self, search_id: str, request_current: Callable[[], bool], finished: threading.Event,
	) -> None:
		while not finished.wait(0.025):
			try:
				if request_current():
					continue
			except (PolicyError, RuntimeError, ValueError):
				pass
			self.stop_analysis(search_id)
			return

	def _run_opponent_move(
		self,
		board: chess.Board,
		options: EngineOptions,
		difficulty: EngineDifficulty,
		session_id: str,
		request_id: str,
		position_revision: int,
		callback: Callable[[OpponentMoveResult], None] | None,
	) -> None:
		with self._lock:
			current = request_id == self._active_search_id
			cancelled = request_id in self._cancelled_searches
		if not current:
			# A queued or running request was superseded; every request must reach a
			# terminal result or the owning game can wait for this move forever.
			self._finish_opponent_move(
				OpponentMoveResult(session_id, request_id, position_revision, None, "Cancelled", cancelled=True),
				callback,
			)
			return
		if cancelled:
			self._finish_opponent_move(
				OpponentMoveResult(session_id, request_id, position_revision, None, "Cancelled", cancelled=True),
				callback,
			)
			return
		try:
			self._require_opponent_authorized()
			self._ensure_engine(options, opponent=True)
			self._require_opponent_authorized()
			with self._lock:
				engine = self._engine
				if engine is None:
					raise RuntimeError("UCI engine failed to start")
			configured_strength, strength_label = self._configure_difficulty(engine, difficulty)
			self._strength_active = bool(configured_strength)
			limit_seconds = resolve_opponent_search(
				options, difficulty, max_seconds=self._max_search_seconds,
			)
			limit = chess.engine.Limit(time=limit_seconds)
			with self._lock:
				cancelled_before_play = request_id in self._cancelled_searches
				if not cancelled_before_play:
					self._opponent_stop = lambda: self._request_engine_stop(engine)
					self._status = AnalysisStatus.ANALYZING
			if cancelled_before_play:
				self._finish_opponent_move(
					OpponentMoveResult(session_id, request_id, position_revision, None, strength_label, cancelled=True),
					callback,
				)
				return
			self._require_opponent_authorized()
			play_result = engine.play(board.copy(stack=True), limit)
			self._require_opponent_authorized()
			move = getattr(play_result, "move", None)
			with self._lock:
				cancelled = request_id in self._cancelled_searches
			if cancelled:
				move_uci = None
				error = None
			elif move is None or move not in board.legal_moves:
				move_uci = None
				error = "Engine did not return a legal move"
			else:
				move_uci = move.uci()
				error = None
			result = OpponentMoveResult(
				session_id,
				request_id,
				position_revision,
				move_uci,
				strength_label,
				error,
				cancelled,
			)
			self._finish_opponent_move(result, callback)
		except Exception as error:
			log.exception("UCI engine opponent search failed")
			self._close_engine()
			with self._lock:
				cancelled = request_id in self._cancelled_searches
			self._finish_opponent_move(OpponentMoveResult(
				session_id,
				request_id,
				position_revision,
				None,
				"Cancelled" if cancelled else difficulty.value.title(),
				None if cancelled else str(error),
				cancelled,
			), callback)

	def _finish_opponent_move(
		self,
		result: OpponentMoveResult,
		callback: Callable[[OpponentMoveResult], None] | None,
	) -> None:
		with self._lock:
			self._cancelled_searches.discard(result.request_id)
			if self._active_search_id == result.request_id:
				self._active_search_id = None
				self._opponent_stop = None
				self._status = AnalysisStatus.CANCELLED if result.cancelled else AnalysisStatus.ERROR if result.error else AnalysisStatus.COMPLETE
		self._deliver_opponent(callback, result)

	@staticmethod
	def _configure_difficulty(engine: Any, difficulty: EngineDifficulty) -> tuple[dict[str, object], str]:
		advertised = engine.options
		elo_option = advertised.get("UCI_Elo")
		limit_option = advertised.get("UCI_LimitStrength")
		if elo_option is not None and limit_option is not None:
			minimum = getattr(elo_option, "min", None)
			maximum = getattr(elo_option, "max", None)
			elo = difficulty.target_elo
			if isinstance(minimum, int):
				elo = max(minimum, elo)
			if isinstance(maximum, int):
				elo = min(maximum, elo)
			engine.configure({"UCI_LimitStrength": True, "UCI_Elo": elo})
			return {"UCI_LimitStrength": True, "UCI_Elo": elo}, f"{difficulty.value.title()} ({elo} Elo)"
		skill_option = advertised.get("Skill Level")
		if skill_option is not None:
			minimum = getattr(skill_option, "min", None)
			maximum = getattr(skill_option, "max", None)
			skill = difficulty.skill_level
			if isinstance(minimum, int):
				skill = max(minimum, skill)
			if isinstance(maximum, int):
				skill = min(maximum, skill)
			engine.configure({"Skill Level": skill})
			return {"Skill Level": skill}, f"{difficulty.value.title()} (Skill Level {skill})"
		return {}, f"{difficulty.value.title()} (bounded {difficulty.fallback_seconds:.2f}s search; engine-specific strength unavailable)"

	@staticmethod
	def _request_engine_stop(engine: Any) -> None:
		stop = getattr(engine, "stop", None)
		if callable(stop):
			stop()
			return
		protocol = getattr(engine, "protocol", None)
		loop = getattr(protocol, "loop", None)
		send_line = getattr(protocol, "send_line", None)
		if loop is not None and callable(send_line):
			loop.call_soon_threadsafe(send_line, "stop")

	@staticmethod
	def _deliver_opponent(
		callback: Callable[[OpponentMoveResult], None] | None,
		result: OpponentMoveResult,
	) -> None:
		if callback is not None:
			try:
				callback(result)
			except Exception:
				log.exception("UCI opponent move callback failed")

	def _finish_cancelled(
		self,
		fen: str,
		search_id: str,
		position_id: str,
		callback: Callable[[AnalysisResult], None] | None,
		started: float,
	) -> None:
		with self._lock:
			self._cancelled_searches.discard(search_id)
			if search_id == self._active_search_id:
				self._active_search_id = None
				self._status = AnalysisStatus.CANCELLED
		result = self._error_result(fen, search_id, position_id, "cancelled", "Analysis was cancelled", started)
		self._deliver(callback, AnalysisResult(
			fen=result.fen,
			search_id=result.search_id,
			position_id=result.position_id,
			depth=None,
			elapsed_ms=result.elapsed_ms,
			nodes=None,
			variations=(),
			status=AnalysisStatus.CANCELLED,
		))

	@staticmethod
	def _supported_multipv(engine: Any, requested: int) -> int | None:
		option = engine.options.get("MultiPV")
		if option is None:
			return None
		maximum = getattr(option, "max", None)
		return min(requested, maximum) if isinstance(maximum, int) else requested

	@staticmethod
	def _make_variation(board: chess.Board, info: dict[str, Any], rank: int, pv_length: int) -> Variation | None:
		score = info.get("score")
		white_score = score.pov(chess.WHITE) if score is not None else None
		mate = white_score.mate() if white_score is not None else None
		centipawns = white_score.score() if white_score is not None and mate is None else None
		uci_moves: list[str] = []
		san_moves: list[str] = []
		variation_board = board.copy(stack=True)
		for move in info.get("pv", ())[:pv_length]:
			if variation_board.is_game_over() or move not in variation_board.legal_moves:
				break
			san_moves.append(variation_board.san(move))
			uci_moves.append(move.uci())
			variation_board.push(move)
		if not san_moves:
			return None
		depth = info.get("depth")
		return Variation(
			rank=rank,
			score_cp=centipawns,
			mate=mate,
			uci_moves=tuple(uci_moves),
			san_moves=tuple(san_moves),
			depth=depth if isinstance(depth, int) else None,
		)

	def _close_engine(self) -> None:
		with self._lock:
			engine = self._engine
			self._engine = None
			self._engine_path = None
			self._engine_identity = None
			self._cache.clear()
			self._strength_active = False
			self._strength_defaults = {}
			self._unsupported_requested.clear()
			self._closing_engine = engine
		if engine is None:
			return
		try:
			engine.quit()
		except Exception:  # noqa: BLE001 - cleanup must continue to closing the engine transport.
			log.warning("UCI engine did not quit cleanly; closing its transport")
		finally:
			try:
				engine.close()
			except Exception:
				log.exception("Could not close UCI engine transport")
			finally:
				self._wait_for_engine_exit(engine, self._shutdown_timeout)
				with self._lock:
					if self._closing_engine is engine:
						self._closing_engine = None

	@staticmethod
	def _wait_for_engine_exit(engine: Any, timeout: float) -> None:
		returncode = getattr(engine, "returncode", None)
		if returncode is None or not hasattr(returncode, "result"):
			return
		try:
			returncode.result(timeout=timeout)
		except TimeoutError:
			log.error("UCI engine process did not exit within %.1f seconds", timeout)
		except Exception:
			log.debug("UCI engine process exited with an error", exc_info=True)

	@staticmethod
	def _stop_handle(analysis: Any) -> None:
		try:
			analysis.stop()
		except Exception:
			log.exception("Could not stop UCI analysis at its time bound")

	def _stop_handle_at_deadline(
		self,
		analysis: Any,
		engine: Any,
		wait_finished: threading.Event,
		timed_out: threading.Event,
	) -> None:
		self._stop_handle(analysis)
		def force_close() -> None:
			if wait_finished.is_set():
				return
			timed_out.set()
			try:
				engine.close()
			except Exception:
				log.exception("Could not force-close UCI engine after search timeout")

		grace = threading.Timer(self._shutdown_timeout, force_close)
		grace.daemon = True
		grace.start()

	@staticmethod
	def _error_result(
		fen: str,
		search_id: str,
		position_id: str,
		code: str,
		message: str,
		started: float | None = None,
	) -> AnalysisResult:
		elapsed = round((time.monotonic() - started) * 1000) if started is not None else 0
		return AnalysisResult(
			fen=fen,
			search_id=search_id,
			position_id=position_id,
			depth=None,
			elapsed_ms=elapsed,
			nodes=None,
			variations=(),
			status=AnalysisStatus.ERROR,
			error=EngineErrorInfo(code=code, message=message),
		)

	def _deliver_authorized(
		self, callback: Callable[[AnalysisResult], None] | None, result: AnalysisResult,
	) -> None:
		try:
			self._require_authorized()
		except PolicyError as error:
			with self._lock:
				if self._active_search_id is None and not self._shutdown:
					self._status = AnalysisStatus.ERROR
			result = self._error_result(
				result.fen, result.search_id, result.position_id, "permission_denied", str(error),
			)
		with self._lock:
			if self._shutdown or result.search_id != self._latest_analysis_id:
				return
		self._deliver(callback, result)

	@staticmethod
	def _deliver(callback: Callable[[AnalysisResult], None] | None, result: AnalysisResult) -> None:
		if callback is not None:
			try:
				callback(result)
			except Exception:
				log.exception("UCI analysis result callback failed")
