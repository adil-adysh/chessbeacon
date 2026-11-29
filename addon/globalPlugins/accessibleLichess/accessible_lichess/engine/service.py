from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from typing import Any

import chess
import chess.engine

from ..policies.capabilities import PolicyError
from .configuration import EngineConfigurationError, validate_engine_options
from .models import AnalysisResult, AnalysisStatus, EngineErrorInfo, EngineOptions, Variation

log = logging.getLogger(__name__)
_ENGINE_OPTIONS = {"Threads": "threads", "Hash": "hash_mb"}


class EngineService:
	"""Owns one external UCI process and serializes its lifecycle off the UI thread."""

	def __init__(
		self,
		*,
		engine_factory: Callable[..., Any] = chess.engine.SimpleEngine.popen_uci,
		startup_timeout: float = 10.0,
		shutdown_timeout: float = 2.0,
		max_search_seconds: float = 600.0,
		authorize: Callable[[], None] | None = None,
	):
		self._engine_factory = engine_factory
		self._startup_timeout = startup_timeout
		self._shutdown_timeout = shutdown_timeout
		self._max_search_seconds = max_search_seconds
		self._authorize = authorize
		self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ChessBeaconEngine")
		self._lock = threading.RLock()
		self._engine: Any | None = None
		self._closing_engine: Any | None = None
		self._engine_path: str | None = None
		self._analysis: Any | None = None
		self._active_search_id: str | None = None
		self._cancelled_searches: set[str] = set()
		self._status = AnalysisStatus.NOT_CONFIGURED
		self._options: EngineOptions | None = None
		self._shutdown = False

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
		fen: str,
		options: EngineOptions | None = None,
		*,
		position_id: str,
		callback: Callable[[AnalysisResult], None] | None = None,
	) -> str:
		self._require_authorized()
		search_id = uuid.uuid4().hex
		self.stop_analysis()
		try:
			board = chess.Board(fen)
			if not board.is_valid():
				raise ValueError("Position is not a valid chess position")
		except (TypeError, ValueError) as error:
			result = self._error_result(fen, search_id, position_id, "invalid_position", str(error))
			self._deliver(callback, result)
			return search_id
		with self._lock:
			if self._shutdown:
				result = self._error_result(fen, search_id, position_id, "shutdown", "Engine service is shut down")
				self._deliver(callback, result)
				return search_id
			selected_options = options or self._options
			self._active_search_id = search_id
			self._status = AnalysisStatus.STARTING
		try:
			with self._lock:
				if self._shutdown:
					self._active_search_id = None
					self._status = AnalysisStatus.SHUTDOWN
					shutdown = True
				else:
					shutdown = False
					self._executor.submit(
						self._run_analysis, board, fen, selected_options, search_id, position_id, callback
					)
		except RuntimeError as error:
			with self._lock:
				self._active_search_id = None
				self._status = AnalysisStatus.ERROR
			self._deliver(
				callback,
				self._error_result(fen, search_id, position_id, "shutdown", "Engine service is shutting down"),
			)
			log.debug("Engine search submission was rejected during shutdown: %s", error)
			return search_id
		if shutdown:
			self._deliver(
				callback,
				self._error_result(fen, search_id, position_id, "shutdown", "Engine service is shut down"),
			)
		return search_id

	def stop_analysis(self, search_id: str | None = None) -> bool:
		with self._lock:
			analysis = self._analysis
			active_search_id = self._active_search_id
			if active_search_id is None or (search_id is not None and active_search_id != search_id):
				return False
			self._cancelled_searches.add(active_search_id)
			self._status = AnalysisStatus.STOPPING
		if analysis is not None:
			try:
				analysis.stop()
			except Exception:
				log.exception("Could not stop UCI analysis")
		return True

	def get_analysis_status(self) -> AnalysisStatus:
		with self._lock:
			return self._status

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

	def _ensure_engine(self, options: EngineOptions) -> None:
		self._require_authorized()
		with self._lock:
			if self._engine is not None and self._engine_path == options.path:
				engine = self._engine
			else:
				engine = None
		if engine is not None:
			self._configure_options(engine, options)
			return
		self._close_engine()
		assert options.path is not None
		engine = self._engine_factory(options.path, timeout=self._startup_timeout)
		try:
			engine.ping()
			self._configure_options(engine, options)
			self._require_authorized()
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
				self._options = options
				if self._active_search_id is None:
					self._status = AnalysisStatus.IDLE
		if shutting_down:
			try:
				engine.quit()
			finally:
				engine.close()
				self._wait_for_engine_exit(engine, self._shutdown_timeout)

	@staticmethod
	def _configure_options(engine: Any, options: EngineOptions) -> None:
		configured = {}
		for name, field in _ENGINE_OPTIONS.items():
			if name not in engine.options:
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
		if configured:
			engine.configure(configured)

	def _run_analysis(
		self,
		board: chess.Board,
		fen: str,
		options: EngineOptions | None,
		search_id: str,
		position_id: str,
		callback: Callable[[AnalysisResult], None] | None,
	) -> None:
		started = time.monotonic()
		timed_out = threading.Event()
		try:
			self._require_authorized()
			with self._lock:
				if search_id != self._active_search_id:
					return
				cancelled_before_start = search_id in self._cancelled_searches
			if cancelled_before_start:
				self._finish_cancelled(fen, search_id, position_id, callback, started)
				return
			if options is None:
				raise EngineConfigurationError("Choose a UCI engine executable first")
			options = validate_engine_options(options)
			if options.path is None:
				raise EngineConfigurationError("Choose a UCI engine executable first")
			self._ensure_engine(options)
			self._require_authorized()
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
					multipv = self._supported_multipv(engine, options.multipv)
					self._status = AnalysisStatus.ANALYZING
			if cancelled_during_startup:
				self._finish_cancelled(fen, search_id, position_id, callback, started)
				return
			limit = chess.engine.Limit(
				time=None if options.depth_limit is not None else options.time_limit,
				depth=options.depth_limit,
			)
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
			try:
				analysis.wait()
			finally:
				wait_finished.set()
				watchdog.cancel()
			if timed_out.is_set():
				raise TimeoutError(f"Engine search exceeded {self._max_search_seconds:g} seconds")
			infos = analysis.multipv
			with self._lock:
				cancelled = search_id in self._cancelled_searches
				self._cancelled_searches.discard(search_id)
				was_active = search_id == self._active_search_id
				if self._analysis is analysis:
					self._analysis = None
				if was_active:
					self._active_search_id = None
			variations = tuple(
				variation
				for rank, info in enumerate(infos[:options.multipv], start=1)
				if (variation := self._make_variation(board, info, rank, options.pv_length)) is not None
			)
			result = AnalysisResult(
				fen=fen,
				search_id=search_id,
				position_id=position_id,
				depth=max((variation.depth or 0 for variation in variations), default=0) or None,
				elapsed_ms=round((time.monotonic() - started) * 1000),
				nodes=next((info["nodes"] for info in infos if isinstance(info.get("nodes"), int)), None),
				variations=variations,
				status=AnalysisStatus.CANCELLED if cancelled else AnalysisStatus.COMPLETE,
			)
			with self._lock:
				if was_active:
					self._status = result.status
			self._deliver(callback, result)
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
			if move not in variation_board.legal_moves:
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

	@staticmethod
	def _deliver(callback: Callable[[AnalysisResult], None] | None, result: AnalysisResult) -> None:
		if callback is not None:
			try:
				callback(result)
			except Exception:
				log.exception("UCI analysis result callback failed")
