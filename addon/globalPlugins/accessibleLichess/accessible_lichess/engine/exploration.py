from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import replace

import chess

from ..application.analysis_jobs import (
	AnalysisCancellationReason,
	AnalysisJobManager,
	AnalysisJobTicket,
)
from ..chess_core.board import resolve_uci_move
from ..policies.capabilities import GameContext, PolicyError
from .models import (
	AnalysisResult,
	AnalysisStatus,
	EngineOptions,
	ExplorationBudgets,
	ExplorationDecision,
	ExplorationLineResult,
	ExplorationResult,
	Variation,
)
from .settings import resolve_exploration_stage_options

log = logging.getLogger(__name__)
_DEFAULT_BUDGETS = ExplorationBudgets()
_PREFETCH_IDLE_SECONDS = 0.075
_ENGINE_JOB_LOCK = threading.Lock()
_ACTIVE_ENGINE_IDS: set[int] = set()
MAX_CANDIDATES = 4
MAX_RANK_DEPTH = 8
MAX_PLIES = 20


class EngineExplorationService:
	"""Run bounded sequential MultiPV searches on temporary positions."""

	def __init__(
		self,
		engine_service,
		*,
		job_manager: AnalysisJobManager | None = None,
		workspace_id: str | None = None,
	):
		self._engine = engine_service
		self._job_manager = job_manager or AnalysisJobManager()
		self._workspace_id = workspace_id or f"exploration:{uuid.uuid4().hex}"
		self._lock = threading.RLock()
		self._job: dict | None = None
		self._starting = False
		self._prefetch_id: str | None = None
		self._prefetch_generation = 0
		self._prefetch_timer: threading.Timer | None = None
		self._unsubscribe_job = self._job_manager.subscribe_invalidations(self._on_job_invalidated)

	def explore_line(
		self,
		fen: str | chess.Board,
		source_position_id: str,
		rank_path: tuple[int, ...],
		requested_plies: int,
		options: EngineOptions,
		*,
		budgets: ExplorationBudgets | None = None,
		authorize: Callable[[], bool] | None,
		is_current: Callable[[str], bool],
		callback: Callable[[ExplorationResult], None],
		source_identity: str | None = None,
		authorization_context: GameContext | str = GameContext.OFFLINE_ANALYSIS,
		policy_revision: int | None = None,
	) -> str:
		budgets = budgets or _DEFAULT_BUDGETS
		self._validate_length(requested_plies, budgets)
		rank_path = tuple(rank_path)
		if not rank_path or len(rank_path) > MAX_RANK_DEPTH or len(rank_path) > requested_plies:
			raise ValueError("Rank path must contain 1 to 8 ranks")
		if any(type(rank) is not int or not 1 <= rank <= MAX_CANDIDATES for rank in rank_path):
			raise ValueError("Ranks must be integers between 1 and 4")
		return self._start(
			fen, source_position_id, requested_plies, options, budgets, authorize, is_current, callback,
			kind="line", rank_path=rank_path, source_identity=source_identity,
			authorization_context=authorization_context, policy_revision=policy_revision,
		)

	def explore_lines(
		self,
		fen: str | chess.Board,
		source_position_id: str,
		requested_count: int,
		requested_plies: int,
		options: EngineOptions,
		*,
		budgets: ExplorationBudgets | None = None,
		authorize: Callable[[], bool] | None,
		is_current: Callable[[str], bool],
		callback: Callable[[ExplorationResult], None],
		source_identity: str | None = None,
		authorization_context: GameContext | str = GameContext.OFFLINE_ANALYSIS,
		policy_revision: int | None = None,
	) -> str:
		if type(requested_count) is not int or not 1 <= requested_count <= MAX_CANDIDATES:
			raise ValueError("Candidate count must be between 1 and 4")
		budgets = budgets or _DEFAULT_BUDGETS
		self._validate_length(requested_plies, budgets)
		return self._start(
			fen, source_position_id, requested_plies, options, budgets, authorize, is_current, callback,
			kind="lines", requested_count=requested_count, source_identity=source_identity,
			authorization_context=authorization_context, policy_revision=policy_revision,
		)

	@staticmethod
	def _validate_length(plies: int, budgets: ExplorationBudgets) -> None:
		if type(plies) is not int or not 1 <= plies <= MAX_PLIES:
			raise ValueError("Exploration length must be between 1 and 20 plies")
		for seconds in (budgets.per_stage_seconds, budgets.overall_seconds):
			if (
				isinstance(seconds, bool) or not isinstance(seconds, (float, int))
				or not 0 < seconds <= threading.TIMEOUT_MAX
			):
				raise ValueError("Exploration time budgets must be finite positive numbers")

	def _start(
		self,
		fen,
		source_id,
		plies,
		options,
		budgets,
		authorize,
		is_current,
		callback,
		*,
		kind,
		rank_path=None,
		requested_count=None,
		source_identity=None,
		authorization_context=GameContext.OFFLINE_ANALYSIS,
		policy_revision=None,
	) -> str:
		try:
			board = fen.copy(stack=True) if isinstance(fen, chess.Board) else chess.Board(fen)
			if not board.is_valid():
				raise ValueError("Position is not a valid chess position")
		except (TypeError, ValueError) as error:
			raise ValueError(str(error)) from error
		if not callable(authorize) or not callable(is_current) or not callable(callback):
			raise TypeError("Exploration requires authorization, current-position, and callback guards")
		self._cancel_prefetch()
		with self._lock:
			if self._job is not None or self._starting:
				raise RuntimeError("An active exploration job already exists")
			self._starting = True
		job_id = uuid.uuid4().hex
		try:
			ticket = self._job_manager.begin(
				self._workspace_id,
				source_identity or self._workspace_id,
				source_id,
				authorization_context,
				policy_revision=policy_revision,
				job_id=job_id,
			)
		except (RuntimeError, ValueError):
			with self._lock:
				self._starting = False
			raise
		with self._lock, _ENGINE_JOB_LOCK:
			engine_identity = id(self._engine)
			active_conflict = self._job is not None or engine_identity in _ACTIVE_ENGINE_IDS
			if active_conflict or not self._job_manager.is_current(ticket):
				conflict = "active" if active_conflict else "superseded"
				self._starting = False
			else:
				conflict = None
				self._starting = False
				_ACTIVE_ENGINE_IDS.add(engine_identity)
				job = {
					"id": job_id, "source": source_id, "plies": plies, "options": options,
					"budgets": budgets, "authorize": authorize, "is_current": is_current,
					"callback": callback, "kind": kind, "rank_path": rank_path or (),
					"requested_count": requested_count, "started": time.monotonic(), "lines": [],
					"board": board, "root_board": board.copy(stack=True),
					"moves_uci": [], "moves_san": [], "depths": [], "decisions": [], "index": 0,
					"candidate_variations": [], "active_search": None, "timer": None,
					"generation": 0, "done": False, "pending": None,
					"analysis_ticket": ticket,
				}
				self._job = job
		if conflict:
			self._job_manager.cancel(ticket)
			if conflict == "active":
				raise RuntimeError("An active exploration job already exists")
			raise RuntimeError("The exploration request was superseded before it started")
		self._begin(job)
		return job_id

	def _begin(self, job):
		if job["board"].is_game_over():
			if not self._allowed(job):
				self._finish(job, "permission or source-position check failed")
				return
			if job["kind"] == "line":
				job["line_complete"] = True
				self._append_explicit_line(job, None)
			self._finish(job, None)
			return
		if job["kind"] == "lines":
			self._search(job, job["board"], job["requested_count"], job["plies"], "root_lines")
		else:
			self._rank_stage(job)

	def _rank_stage(self, job):
		if job["index"] < len(job["rank_path"]):
			rank = job["rank_path"][job["index"]]
			legal_count = job["board"].legal_moves.count()
			if rank > legal_count:
				self._finish(job, f"Rank {rank} is unavailable at a position with {legal_count} legal moves")
				return
			self._search(job, job["board"], rank, min(job["options"].pv_length, MAX_PLIES), "rank")
		elif len(job["moves_uci"]) < job["plies"]:
			remaining = job["plies"] - len(job["moves_uci"])
			self._search(job, job["board"], 1, remaining, "continuation")
		else:
			self._search(job, job["board"], 1, 1, "evaluate")

	def _search(self, job, board, multipv, pv_length, stage):
		if not self._allowed(job):
			self._finish(job, "permission or source-position check failed")
			return
		if time.monotonic() - job["started"] >= job["budgets"].overall_seconds:
			self._finish(job, "overall_timeout")
			return
		job["generation"] += 1
		generation = job["generation"]
		job["stage"] = stage
		job["pending"] = None
		stage_options = resolve_exploration_stage_options(
			job["options"], job["budgets"], multipv=multipv, pv_length=pv_length,
		)
		remaining = max(0.001, job["budgets"].overall_seconds - (time.monotonic() - job["started"]))
		deadline = min(job["budgets"].per_stage_seconds, remaining)
		timeout_error = "overall_timeout" if remaining <= job["budgets"].per_stage_seconds else "stage_timeout"
		job["timer"] = threading.Timer(deadline, self._timeout, (job, generation, timeout_error))
		job["timer"].daemon = True
		job["timer"].start()
		stage_id = f"{job['id']}:{generation}"

		def receive(result):
			with self._lock:
				if self._job is not job or job["done"] or job["generation"] != generation:
					return
				if job["active_search"] is None:
					job["pending"] = result
					return
			self._on_result(job, generation, board.fen(), result)

		def stage_is_current() -> bool:
			with self._lock:
				active = self._job is job and not job["done"] and job["generation"] == generation
			return active and self._allowed(job)

		try:
			search_id = self._engine.start_analysis(
				board, stage_options, position_id=stage_id, callback=receive, use_cache=True,
				request_current=stage_is_current,
			)
		except (PolicyError, RuntimeError, ValueError) as error:
			self._finish(job, str(error))
			return
		with self._lock:
			if self._job is not job or job["done"] or job["generation"] != generation:
				self._engine.stop_analysis(search_id)
				return
			job["active_search"] = search_id
			pending = job["pending"]
			job["pending"] = None
		if pending is not None:
			self._on_result(job, generation, board.fen(), pending)

	def _on_result(self, job, generation, fen, result: AnalysisResult):
		with self._lock:
			if self._job is not job or job["done"] or job["generation"] != generation:
				return
			if job["timer"] is not None:
				job["timer"].cancel()
			job["timer"] = None
			job["active_search"] = None
		if not self._allowed(job):
			self._finish(job, "permission or source-position check failed")
			return
		if result.fen != fen or result.status != AnalysisStatus.COMPLETE:
			message = result.error.message if result.error else result.status.value
			self._finish(job, message)
			return
		stage = job["stage"]
		variations = result.variations
		if stage in ("rank", "continuation"):
			wanted = job["rank_path"][job["index"]] if stage == "rank" else 1
			variation = next((item for item in variations if item.rank == wanted), None)
			if stage == "continuation" and (variation is None or not variation.uci_moves):
				job["line_complete"] = False
				self._append_explicit_line(job, variation)
				self._finish(job, None)
				return
			if variation is None:
				self._finish(job, f"Requested rank {wanted} was not returned")
				return
			if stage == "rank":
				remaining = job["plies"] - len(job["moves_uci"])
				last_selector = job["index"] + 1 == len(job["rank_path"])
				pv_sufficient = last_selector and len(variation.uci_moves) >= remaining
				count = remaining if pv_sufficient else 1
				moves = variation.uci_moves[:count]
				sans = variation.san_moves[:count]
				if not moves:
					self._finish(job, f"Requested rank {wanted} did not contain a move")
					return
			else:
				remaining = job["plies"] - len(job["moves_uci"])
				moves, sans = variation.uci_moves[:remaining], variation.san_moves[:remaining]
			decision = ExplorationDecision(len(job["moves_uci"]) + 1, fen, variation, result.cache_hit)
			count = self._apply_pv(job["board"], moves, sans)
			if count is None:
				self._finish(job, "Engine returned an illegal variation")
				return
			job["moves_uci"].extend(moves[:count])
			job["moves_san"].extend(sans[:count])
			job["decisions"].append(decision)
			if result.depth is not None:
				job["depths"].append(result.depth)
			if job["board"].is_game_over():
				job["line_complete"] = True
				self._append_explicit_line(job, None)
				self._finish(job, None)
			elif stage == "rank":
				job["index"] += 1
				self._rank_stage(job)
			else:
				self._rank_stage(job)
		elif stage == "root_lines":
			valid = []
			for variation in variations:
				if not self._variation_is_legal(job["board"], variation):
					self._finish(job, "Engine returned an illegal variation")
					return
				valid.append(variation)
			job["candidate_variations"] = valid
			job["root_cache_hit"] = result.cache_hit
			job["candidate_index"] = 0
			self._evaluate_next_candidate(job)
		elif stage in {"candidate_continue", "candidate_evaluate"}:
			variation = variations[0] if variations else None
			board = job["candidate_board"]
			if stage == "candidate_continue" and variation is not None and variation.uci_moves:
				remaining = job["plies"] - len(job["candidate_moves"])
				moves = variation.uci_moves[:remaining]
				sans = variation.san_moves[:remaining]
				count = self._apply_pv(board, moves, sans)
				if count is None:
					self._finish(job, "Engine returned an illegal variation")
					return
				job["decisions"].append(
					ExplorationDecision(len(job["candidate_moves"]) + 1, fen, variation, result.cache_hit)
				)
				job["candidate_moves"] += moves[:count]
				job["candidate_sans"] += sans[:count]
				self._continue_candidate(job)
			else:
				self._finish_candidate(job, variation)
		elif stage == "evaluate":
			if job["kind"] == "lines":
				self._finish(job, None)
			else:
				variation = variations[0] if variations else None
				self._append_explicit_line(job, variation)
				self._finish(job, None)

	def _evaluate_next_candidate(self, job):
		if job["candidate_index"] >= len(job["candidate_variations"]):
			self._finish(job, None)
			return
		candidate = job["candidate_variations"][job["candidate_index"]]
		board = job["board"].copy(stack=True)
		moves = candidate.uci_moves[:job["plies"]]
		sans = candidate.san_moves[:len(moves)]
		count = self._apply_pv(board, moves, sans)
		if count is None:
			self._finish(job, "Engine returned an illegal variation")
			return
		job["candidate_board"] = board
		job["candidate_moves"] = moves[:count]
		job["decisions"] = [ExplorationDecision(1, job["board"].fen(), candidate, job["root_cache_hit"])]
		job["candidate_sans"] = sans[:count]
		self._continue_candidate(job)

	def _continue_candidate(self, job):
		board = job["candidate_board"]
		remaining = job["plies"] - len(job["candidate_moves"])
		if board.is_game_over():
			self._finish_candidate(job, None)
		elif remaining > 0:
			self._search(job, board, 1, remaining, "candidate_continue")
		else:
			self._search(job, board, 1, 1, "candidate_evaluate")

	def _finish_candidate(self, job, evaluation):
		candidate = job["candidate_variations"][job["candidate_index"]]
		board = job["candidate_board"]
		moves = job["candidate_moves"]
		complete = board.is_game_over() or len(moves) >= job["plies"]
		self._append_line(job, candidate.rank, moves, job["candidate_sans"], board, evaluation, complete)
		job["candidate_index"] += 1
		self._evaluate_next_candidate(job)

	def _append_explicit_line(self, job, evaluation):
		board = job["board"]
		self._append_line(
			job, job["rank_path"], job["moves_uci"], job["moves_san"], board,
			evaluation, bool(job.get("line_complete", len(job["moves_uci"]) >= job["plies"])),
		)

	def _append_line(self, job, ranks, moves, sans, board, evaluation, complete):
		line = self._make_line(job, ranks, moves, sans, board, evaluation, complete)
		job["lines"].append(line)

	def _make_line(self, job, ranks, moves, sans, board, evaluation, complete):
		count = len(moves)
		outcome = board.outcome() if evaluation is None else None
		return ExplorationLineResult(
			rank_path=(ranks,) if isinstance(ranks, int) else tuple(ranks),
			uci_moves=tuple(moves), san_moves=tuple(sans), final_fen=board.fen(),
			score_cp=evaluation.score_cp if evaluation else None,
			mate=evaluation.mate if evaluation else None,
			depth=evaluation.depth if evaluation else None,
			stage_depths=tuple(job["depths"]),
			elapsed_ms=round((time.monotonic() - job["started"]) * 1000),
			settings=job["options"], complete=complete, decisions=tuple(job["decisions"]),
			terminal_result=outcome.result() if outcome is not None else None,
			explanation=None if complete else f"Engine returned {count} of {job['plies']} requested plies",
		)

	@staticmethod
	def _apply_pv(board, moves, sans) -> int | None:
		"""Apply a legal SAN/UCI prefix through the first terminal position."""
		if len(moves) != len(sans):
			return None
		for index, (uci, san) in enumerate(zip(moves, sans, strict=True)):
			if board.is_game_over():
				return index
			try:
				move = resolve_uci_move(board, uci)
			except (ValueError, TypeError):
				return None
			if board.san(move) != san:
				return None
			board.push(move)
		return len(moves)

	@classmethod
	def _variation_is_legal(cls, board, variation: Variation):
		return cls._apply_pv(board.copy(stack=True), variation.uci_moves, variation.san_moves) is not None

	def _allowed(self, job):
		if not self._job_manager.is_current(job["analysis_ticket"]):
			return False
		return self._authorization_allowed(job) and self._source_position_is_current(job)

	@staticmethod
	def _authorization_allowed(job):
		try:
			return bool(job["authorize"]())
		except (PolicyError, RuntimeError, ValueError):
			return False

	@staticmethod
	def _source_position_is_current(job):
		try:
			return bool(job["is_current"](job["source"]))
		except (PolicyError, RuntimeError, ValueError):
			return False

	def _timeout(self, job, generation, error):
		with self._lock:
			if self._job is not job or job["done"] or job["generation"] != generation:
				return
			search_id = job["active_search"]
			job["active_search"] = None
		self._finish(job, error, stop_search=search_id)

	def _cancel_prefetch(self) -> bool:
		with self._lock:
			self._prefetch_generation += 1
			search_id, self._prefetch_id = self._prefetch_id, None
			timer, self._prefetch_timer = self._prefetch_timer, None
		if timer is not None:
			timer.cancel()
		return search_id is not None and self._engine.stop_analysis(search_id)

	def cancel_prefetch(self) -> bool:
		"""Cancel pending speculative work without cancelling an active exploration."""
		return self._cancel_prefetch()

	@property
	def has_active_job(self) -> bool:
		with self._lock:
			return self._job is not None or self._starting

	def cancel(
		self,
		job_id: str | None = None,
		*,
		reason: AnalysisCancellationReason = AnalysisCancellationReason.USER_STOPPED,
	) -> bool:
		prefetch_cancelled = self._cancel_prefetch() if job_id is None else False
		with self._lock:
			job = self._job
			if job is None or (job_id is not None and job["id"] != job_id):
				return prefetch_cancelled
			ticket = job["analysis_ticket"]
		return self._job_manager.cancel(ticket, reason=reason)

	def configuration_changed(self, options: EngineOptions) -> bool:
		with self._lock:
			job = self._job
			if job is None:
				return False
			active = job["options"]
			compatible = active.multipv >= options.multipv and replace(
				active,
				multipv=options.multipv,
				verbosity=options.verbosity,
				prefetch=options.prefetch,
			) == options
			job_id = job["id"]
		if compatible:
			return False
		return self.cancel(job_id, reason=AnalysisCancellationReason.ENGINE_CONFIGURATION_CHANGED)

	def close(self) -> None:
		"""Cancel owned exploration work and detach from a shared job manager."""
		self.cancel(reason=AnalysisCancellationReason.WORKSPACE_CLOSED)
		self._unsubscribe_job()

	def _on_job_invalidated(self, ticket: AnalysisJobTicket) -> None:
		with self._lock:
			job = self._job
			if job is None or job["analysis_ticket"] != ticket:
				return
			job["done"] = True
			job["generation"] += 1
			if job["timer"] is not None:
				job["timer"].cancel()
			job["timer"] = None
			search_id = job["active_search"]
			job["active_search"] = None
			self._job = None
			with _ENGINE_JOB_LOCK:
				_ACTIVE_ENGINE_IDS.discard(id(self._engine))
		if search_id is not None:
			self._engine.stop_analysis(search_id)

	def _finish(self, job, error, *, stop_search=None):
		with self._lock:
			if self._job is not job or job["done"]:
				return
			job["done"] = True
			prefetch_generation = self._prefetch_generation
			if job["timer"] is not None:
				job["timer"].cancel()
			job["timer"] = None
			self._job = None
			with _ENGINE_JOB_LOCK:
				_ACTIVE_ENGINE_IDS.discard(id(self._engine))
		if stop_search is not None:
			self._engine.stop_analysis(stop_search)
		authorized = self._authorization_allowed(job)
		source_current = self._source_position_is_current(job)
		if error is None and not (authorized and source_current):
			error = "permission or source-position check failed"
		complete = error is None and all(line.complete for line in job["lines"])
		if job["kind"] == "lines" and len(job["candidate_variations"]) < job["requested_count"]:
			complete = False
		result = ExplorationResult(
			job_id=job["id"], source_position_id=job["source"], lines=tuple(job["lines"]),
			requested_plies=job["plies"], complete=complete, error=error,
			requested_count=job["requested_count"],
			available_count=len(job["candidate_variations"]) if job["kind"] == "lines" else 1,
			elapsed_ms=round((time.monotonic() - job["started"]) * 1000),
		)
		if not self._job_manager.accept_result(
			job["analysis_ticket"],
			authorized=authorized,
			source_current=source_current,
			successful=error is None and complete,
		):
			return
		try:
			job["callback"](result)
		except Exception:
			log.exception("Engine exploration result callback failed")
		if job["options"].prefetch and result.complete and result.lines:
			with self._lock:
				if prefetch_generation == self._prefetch_generation:
					timer = threading.Timer(
						_PREFETCH_IDLE_SECONDS, self._prefetch_reply, (job, result, prefetch_generation),
					)
					timer.daemon = True
					self._prefetch_timer = timer
					timer.start()

	def _prefetch_reply(self, job, result: ExplorationResult, generation: int) -> None:
		with self._lock:
			if generation != self._prefetch_generation:
				return
			self._prefetch_timer = None
		if not self._allowed(job):
			return
		moves = result.lines[0].uci_moves
		if not moves:
			return
		board = job["root_board"].copy(stack=True)
		board.push_uci(moves[0])
		if board.is_game_over():
			return
		options = resolve_exploration_stage_options(
			job["options"], job["budgets"], multipv=1, pv_length=min(job["options"].pv_length, MAX_PLIES),
		)
		def prefetch_current() -> bool:
			with self._lock:
				if generation != self._prefetch_generation or self._job is not None or self._starting:
					return False
			return self._allowed(job)

		try:
			search_id = self._engine.try_prefetch(
				board, options, position_id=f"{job['id']}:reply", request_current=prefetch_current,
			)
		except (PolicyError, RuntimeError, ValueError):
			return
		if search_id is None:
			return
		with self._lock:
			if generation == self._prefetch_generation:
				self._prefetch_id = search_id
				return
		self._engine.stop_analysis(search_id)
