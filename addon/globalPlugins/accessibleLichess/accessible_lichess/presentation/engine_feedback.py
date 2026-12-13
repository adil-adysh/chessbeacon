"""Speak engine results in chess terms, from the exact position that was analysed.

This module is the single presenter for candidate moves, evaluations, suggested
lines and engine errors. Both board workspaces call it, so wording cannot drift
between them. Engine lines are replayed from their root position, so the moving
color and move number are always correct.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path, PureWindowsPath

from ..chess_core.board import BoardState
from ..chess_core.move_line import describe_uci_line
from ..engine.models import (
	EngineCapabilities,
	EngineOptions,
	ExplorationBudgets,
	ExplorationLineResult,
	ExplorationResult,
	Variation,
)
from ..engine.settings import prefetch_block_reason
from ..policies.capabilities import PolicyError
from .move_speech import Verbosity, describe_move, describe_san, verbosity_from_setting

__all__ = [
	"EngineFeedbackPresenter",
	"describe_best_move",
	"describe_engine_error",
	"describe_engine_settings",
	"describe_exploration_line",
	"describe_exploration_request",
	"describe_exploration_summary",
	"describe_feedback_error",
	"describe_line_boundary",
	"describe_line_details",
	"format_evaluation",
	"format_variation",
	"variation_by_rank",
]

_CHOICE_NAMES = {1: "First choice", 2: "Second choice", 3: "Third choice"}


def describe_line_boundary(edge: str, side_to_move: str) -> str:
	"""Name the boundary position and whose turn it is, not the move just crossed."""
	if edge not in {"start", "end"}:
		raise ValueError("edge must be 'start' or 'end'")
	if side_to_move not in {"white", "black"}:
		raise ValueError("side_to_move must be 'white' or 'black'")
	side = side_to_move.capitalize()
	if edge == "start":
		return f"Starting position of the suggested line. {side} to move."
	return f"End of the suggested line. {side} to move."


def _choice(rank: int) -> str:
	return _CHOICE_NAMES.get(rank, f"Choice number {rank}")


def _length_phrase(plies: int) -> str:
	"""Say a search length in moves, the way players and the command count it.

	A command length counts complete moves, so the speech never talks about
	plies; an odd explicit plies length is spoken as a half move.
	"""
	if plies < 1:
		raise ValueError("Exploration length must be positive")
	if plies == 1:
		return "half a move"
	if plies % 2:
		return f"{plies // 2} and a half moves"
	moves = plies // 2
	return "1 move" if moves == 1 else f"{moves} moves"


def _sentence(text: str) -> str:
	"""Finish a move description with a full stop without doubling it."""
	return text if text.endswith((".", "!", "?")) else f"{text}."


def _choice_name(rank: int, *, article: bool = False) -> str:
	name = {1: "first", 2: "second", 3: "third"}.get(rank, f"number {rank}")
	return f"the {name} choice" if article else f"{name} choice"


def _pawn_phrase(centipawns: int) -> str:
	pawns = centipawns / 100
	if 0.4 <= pawns <= 0.6:
		return "about half a pawn"
	if 0.9 <= pawns <= 1.1:
		return "about one pawn"
	return f"about {pawns:.1f} pawns"


def _score_sentence(score_cp: int | None, mate: int | None, *, explicit: bool, verbosity: Verbosity) -> str:
	if mate is not None:
		return f"{'White' if mate > 0 else 'Black'} mates in {abs(mate)}."
	if score_cp is None:
		return "The evaluation is unavailable."
	if score_cp == 0:
		return "The position is equal."
	side = "White" if score_cp > 0 else "Black"
	magnitude = abs(score_cp)
	if magnitude < 50:
		phrase = f"{side} is slightly better."
	elif magnitude < 150:
		phrase = f"{side} has a small advantage."
	elif magnitude < 350:
		phrase = f"{side} is clearly better."
	elif magnitude < 750:
		phrase = f"{side} has a winning advantage."
	else:
		phrase = f"{side} is winning."
	if explicit and verbosity is not Verbosity.MINIMAL and magnitude < 350:
		phrase = f"{phrase[:-1]}, {_pawn_phrase(magnitude)}."
	return phrase


def _root_fen(line: Variation | ExplorationLineResult, root_fen: str | None) -> str | None:
	decisions = getattr(line, "decisions", ())
	if decisions:
		return decisions[0].fen
	return root_fen


def _san_descriptions(san_moves: Sequence[str], root_fen: str, verbosity: Verbosity) -> tuple[str, ...]:
	"""Fallback description that still knows the starting color and move number."""
	board = BoardState(root_fen).board
	descriptions: list[str] = []
	for san in san_moves:
		descriptions.append(
			describe_san(
				san,
				color="white" if board.turn else "black",
				move_number=board.fullmove_number,
				verbosity=verbosity,
			)
		)
		try:
			board.push_san(san)
		except ValueError:
			break
	return tuple(descriptions)


def _line_descriptions(
	line: Variation | ExplorationLineResult,
	root_fen: str | None,
	verbosity: Verbosity = Verbosity.STANDARD,
) -> tuple[str, ...]:
	fen = _root_fen(line, root_fen)
	if fen:
		try:
			return tuple(describe_move(record, verbosity) for record in describe_uci_line(fen, line.uci_moves))
		except (ValueError, TypeError):
			pass
	if fen and line.san_moves:
		return _san_descriptions(line.san_moves, fen, verbosity)
	return ()


def format_evaluation(variation: Variation, *, explicit: bool = False, verbosity: Verbosity = Verbosity.STANDARD) -> str:
	"""One sentence describing an evaluation, with no engine jargon by default."""
	return _score_sentence(variation.score_cp, variation.mate, explicit=explicit, verbosity=verbosity_from_setting(verbosity))


def format_variation(
	variation: Variation,
	root_fen: str | None = None,
	verbosity: Verbosity = Verbosity.STANDARD,
	*,
	full_line: bool = False,
) -> str:
	"""Describe one candidate line: choice, first move, evaluation and suggested continuation."""
	verbosity = verbosity_from_setting(verbosity)
	evaluation = format_evaluation(variation, verbosity=verbosity)
	descriptions = _line_descriptions(variation, root_fen, verbosity)
	if not descriptions:
		return f"{_choice(variation.rank)}: no move is available. {evaluation}"
	if verbosity is Verbosity.ADVANCED and not full_line:
		return f"{descriptions[0]}, {evaluation}"
	text = f"{_choice(variation.rank)}: {descriptions[0]}. {evaluation}"
	if full_line or verbosity is Verbosity.BEGINNER:
		text += f" Suggested line: {'. '.join(descriptions)}."
		if variation.depth is not None:
			text += f" Depth {variation.depth}."
	return text


def describe_best_move(
	variation: Variation,
	root_fen: str | None = None,
	verbosity: Verbosity = Verbosity.STANDARD,
) -> str:
	"""Name the requested candidate the same way in every workspace."""
	return format_variation(variation, root_fen, verbosity)


def _exploration_evaluation(line: ExplorationLineResult) -> str:
	if line.terminal_result is not None:
		return {"1-0": "White wins.", "0-1": "Black wins.", "1/2-1/2": "The game is drawn."}[line.terminal_result]
	return _score_sentence(line.score_cp, line.mate, explicit=False, verbosity=Verbosity.STANDARD)


def describe_exploration_line(
	line: ExplorationLineResult | Variation,
	root_fen: str | None = None,
	verbosity: Verbosity = Verbosity.STANDARD,
) -> str:
	verbosity = verbosity_from_setting(verbosity)
	if isinstance(line, Variation):
		return format_variation(line, root_fen, verbosity)
	descriptions = _line_descriptions(line, root_fen, verbosity)
	evaluation = _exploration_evaluation(line)
	if not descriptions:
		return f"{_choice(line.rank)}: no move is available. {evaluation}"
	if verbosity is Verbosity.MINIMAL:
		return f"{descriptions[0]}, {evaluation}"
	text = f"{_choice(line.rank)}: {descriptions[0]}. {evaluation}"
	if verbosity is Verbosity.DETAILED:
		text += f" Suggested line: {'. '.join(descriptions)}."
		if line.depth is not None:
			text += f" Depth {line.depth}."
	if not line.complete and verbosity is not Verbosity.MINIMAL:
		text += " Found part of the requested line."
	return text


def describe_exploration_request(
	rank_path: tuple[int, ...],
	requested_plies: int,
	*,
	line_count: int | None = None,
	continued_from_ply: int | None = None,
) -> str:
	if requested_plies < 1:
		raise ValueError("Requested exploration length must be positive")
	if continued_from_ply is not None and continued_from_ply < 1:
		raise ValueError("Continued exploration must start at a positive move")
	continuation = (
		f" Continuing from move {continued_from_ply} of the current line."
		if continued_from_ply is not None
		else ""
	)
	length = _length_phrase(requested_plies)
	if line_count is not None:
		if line_count < 1:
			raise ValueError("Requested line count must be positive")
		lines = "engine line" if line_count == 1 else "engine lines"
		return f"Calculating up to {line_count} {lines}, looking {length} ahead.{continuation}"
	if not rank_path or any(rank < 1 for rank in rank_path):
		raise ValueError("Exploration rank path must contain positive ranks")
	path = ", then ".join(_choice_name(rank, article=True) for rank in rank_path)
	return f"Looking {length} ahead for {path}.{continuation}"


def describe_exploration_summary(result: ExplorationResult) -> str:
	if result.error == "stage_timeout":
		return "The engine could not finish calculating this line."
	if result.error == "overall_timeout":
		return "The engine took too long. Try fewer lines or a shorter continuation."
	if result.error:
		return describe_engine_error(result.error)
	count = len(result.lines)
	if result.requested_count is not None and result.available_count < result.requested_count:
		return f"Found {result.available_count} of the {result.requested_count} requested lines."
	partial = any(not line.complete for line in result.lines)
	if partial or not result.complete:
		summary = "Found part of the requested line."
		if count:
			summary += f" {count} engine line{'s' if count != 1 else ''} available."
	else:
		summary = f"{count} engine line{'s' if count != 1 else ''} ready."
	if count:
		summary += " Press Alt Shift D to explore. Escape returns to the starting position."
	return summary


def describe_line_details(
	line: ExplorationLineResult | Variation,
	root_fen: str | None = None,
	verbosity: Verbosity = Verbosity.INTERMEDIATE,
) -> str:
	"""Advanced details, shown only when the user asks for them."""
	if isinstance(line, Variation):
		return format_variation(line, root_fen, verbosity, full_line=True)
	decisions = {decision.ply: decision for decision in line.decisions}
	descriptions = _line_descriptions(line, root_fen, verbosity)
	parts: list[str] = []
	for ply, description in enumerate(descriptions, start=1):
		decision = decisions.get(ply)
		if decision is None:
			parts.append(f"Move {ply} of this line: {description}. Followed the engine's suggested continuation.")
			continue
		provenance = "Reused from an earlier search." if decision.cache_hit else "Searched now."
		score = format_evaluation(decision.variation)
		depth = f" Depth {decision.variation.depth}." if decision.variation.depth is not None else ""
		choice = f" {_choice(decision.variation.rank)} after the previous move."
		parts.append(f"Move {ply} of this line: {description}.{choice} {provenance} {score}{depth}")
	parts.append(f"End of the suggested line. {describe_exploration_line(line, root_fen, verbosity)}")
	return " ".join(parts)


def variation_by_rank(variations: Sequence[Variation], rank: int) -> Variation | None:
	"""Find the candidate with its engine-reported rank without inventing missing lines."""
	return next((variation for variation in variations if variation.rank == rank), None)


def describe_engine_settings(
	options: EngineOptions,
	capabilities: EngineCapabilities | None = None,
	budgets: ExplorationBudgets | None = None,
) -> str:
	"""Read back the effective settings and explain operation-specific limits."""
	parts = []
	if options.path:
		engine_path = options.path
		engine_name = PureWindowsPath(engine_path).name if "\\" in engine_path else Path(engine_path).name
		parts.append(f"Engine: {engine_name}.")
	else:
		parts.append("No engine executable is configured.")
	unsupported = capabilities.unsupported_requested if capabilities is not None else frozenset()
	if "Threads" in unsupported:
		parts.append("This engine does not support changing the number of threads.")
	else:
		parts.append(f"{options.threads} threads.")
	if "Hash" in unsupported:
		parts.append("This engine does not support changing the hash memory.")
	else:
		parts.append(f"Hash memory: {options.hash_mb} megabytes.")
	if options.depth_limit is not None and options.node_limit is not None:
		parts.append(
			f"Depth {options.depth_limit} and {options.node_limit:,} nodes; "
			"the time limit is not sent."
		)
	elif options.depth_limit is not None:
		parts.append(f"Depth {options.depth_limit}; the time limit is not sent.")
	elif options.node_limit is not None:
		parts.append(f"Node limit {options.node_limit:,}; the time limit is not sent.")
	else:
		parts.append(f"Analysis time: {options.time_limit:g} seconds.")
	if options.multipv > 1:
		if capabilities is not None and not capabilities.multipv_supported:
			parts.append("This engine does not support multiple candidate lines.")
		else:
			parts.append(f"Up to {options.multipv} candidate lines.")
	parts.append(f"Suggested lines are shown to {options.pv_length} plies.")
	if budgets is not None:
		parts.append(
			f"Line exploration: {budgets.per_stage_seconds:g} seconds per calculation "
			f"and {budgets.overall_seconds:g} seconds in total."
		)
	parts.append(f"Speech verbosity: {options.verbosity}.")
	if not options.prefetch:
		parts.append("Prefetch is disabled.")
	else:
		reason = prefetch_block_reason(options)
		if reason == "depth_limit":
			parts.append("Prefetch is enabled but inactive because a depth limit is configured.")
		elif reason == "node_limit":
			parts.append("Prefetch is enabled but inactive because a node limit is configured.")
		elif reason == "time_limit":
			parts.append("Prefetch is enabled but inactive because the analysis time is longer than 2 seconds.")
		else:
			parts.append("Prefetch is enabled.")
	if capabilities is None:
		parts.append("Engine capability checks are unavailable until the engine starts.")
	return " ".join(parts)


class EngineFeedbackPresenter:
	"""Format every engine announcement with the current presentation preference.

	Callers cannot forget to pass verbosity: one presenter is created per workspace and
	the preference is resolved at announcement time, so a changed setting applies to
	subsequent speech without reopening the workspace.
	"""

	def __init__(self, verbosity: Callable[[], Verbosity] | None = None):
		self._verbosity = verbosity or (lambda: Verbosity.STANDARD)

	def _current(self) -> Verbosity:
		return verbosity_from_setting(self._verbosity())

	def evaluation(self, variation: Variation, *, explicit: bool = False) -> str:
		return format_evaluation(variation, explicit=explicit, verbosity=self._current())

	def variation(self, variation: Variation, root_fen: str | None = None) -> str:
		return format_variation(variation, root_fen, self._current())

	def best_move(self, variation: Variation, root_fen: str | None = None) -> str:
		return describe_best_move(variation, root_fen, self._current())

	def best_move_only(self, variation: Variation, root_fen: str | None = None) -> str:
		"""Name the first choice alone, for the shortest announcement mode."""
		descriptions = _line_descriptions(variation, root_fen, self._current())
		if not descriptions:
			return "No best move is available for this position."
		return f"Best move: {_sentence(descriptions[0])}"

	def candidate_summary(self, variation: Variation, root_fen: str | None = None) -> str:
		"""Name a requested candidate's rank, move and evaluation without its line."""
		verbosity = self._current()
		descriptions = _line_descriptions(variation, root_fen, verbosity)
		evaluation = format_evaluation(variation, explicit=True, verbosity=verbosity)
		if not descriptions:
			return f"{_choice(variation.rank)}: no move is available. {evaluation}"
		return f"{_choice(variation.rank)}: {_sentence(descriptions[0])} {evaluation}"

	def evaluation_summary(self, variation: Variation, root_fen: str | None = None) -> str:
		"""First choice plus its evaluation, without the suggested continuation."""
		descriptions = _line_descriptions(variation, root_fen, self._current())
		evaluation = format_evaluation(variation, explicit=True, verbosity=self._current())
		if not descriptions:
			return f"No best move is available for this position. {evaluation}"
		return f"Best move: {_sentence(descriptions[0])} {evaluation}"

	def exploration_line(self, line: ExplorationLineResult | Variation, root_fen: str | None = None) -> str:
		return describe_exploration_line(line, root_fen, self._current())

	def exploration_request(
		self,
		rank_path: tuple[int, ...],
		requested_plies: int,
		*,
		line_count: int | None = None,
		continued_from_ply: int | None = None,
	) -> str:
		return describe_exploration_request(
			rank_path,
			requested_plies,
			line_count=line_count,
			continued_from_ply=continued_from_ply,
		)

	def exploration_summary(self, result: ExplorationResult) -> str:
		return describe_exploration_summary(result)

	def line_details(self, line: ExplorationLineResult | Variation, root_fen: str | None = None) -> str:
		return describe_line_details(line, root_fen, self._current())

	def settings_summary(
		self,
		options: EngineOptions,
		capabilities: EngineCapabilities | None = None,
		budgets: ExplorationBudgets | None = None,
	) -> str:
		return describe_engine_settings(options, capabilities, budgets)


def describe_engine_error(code: str) -> str:
	"""Return a short, actionable announcement without exposing exception internals."""
	return {
		"invalid_position": "This chess position cannot be analyzed.",
		"invalid_configuration": "Check the engine path and analysis settings.",
		"search_timeout": "The engine took too long. Try a shorter analysis.",
		"stage_timeout": "The engine could not finish calculating this line.",
		"overall_timeout": "The engine took too long. Try fewer lines or a shorter continuation.",
		"permission_denied": "Engine analysis is not allowed in this game.",
		"authorization_stale": "The position has changed. Try again.",
		"stale_result": "That result is out of date.",
		"engine_error": "The chess engine stopped unexpectedly.",
		"shutdown": "Engine analysis is no longer available.",
		"cancelled": "Analysis stopped.",
	}.get(code, "Engine analysis failed. Check the engine configuration and try again.")


def describe_feedback_error(error: BaseException) -> str:
	"""Keep hand-written messages; never expose filesystem or library internals."""
	if isinstance(error, (ValueError, PolicyError)):
		return str(error)
	if type(error).__name__ in {"LichessAPIError", "OAuthError"}:
		return str(error)
	if isinstance(error, OSError):
		return "A file operation failed."
	if type(error).__name__ == "EngineError":
		return describe_engine_error("engine_error")
	return "Something went wrong. See the NVDA log for details."
