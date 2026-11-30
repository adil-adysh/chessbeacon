from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..controller.interaction_mode import InteractionMode
from ..engine.branch import AnalysisBranch
from ..engine.models import ExplorationLineResult, ExplorationResult
from ..policies.capabilities import PolicyError
from ..presentation.speech import format_interaction_mode


@dataclass(frozen=True)
class ViewSnapshot:
	source_session_id: str
	position_id: str
	fen: str
	selected_square: str
	white_at_bottom: bool


class AnalysisModeCoordinator:
	"""Keep source viewing and hypothetical analysis branches independent."""

	def __init__(
		self,
		source_session_id: str,
		mode_state,
		*,
		get_source_position: Callable[[], tuple[str, str]],
		get_view_snapshot: Callable[[], ViewSnapshot],
		restore_view: Callable[[ViewSnapshot], None],
		show_branch: Callable[[AnalysisBranch], None],
		can_analyze: Callable[[], bool],
		can_play: Callable[[], bool],
		announce: Callable[[str], None],
	):
		if not source_session_id:
			raise ValueError("Source session identity must not be empty")
		self.source_session_id = source_session_id
		self.mode_state = mode_state
		self._get_source_position = get_source_position
		self._get_view_snapshot = get_view_snapshot
		self._restore_view_callback = restore_view
		self._show_branch_callback = show_branch
		self._can_analyze = can_analyze
		self._can_play = can_play
		self._announce = announce
		self._branches: dict[tuple[str, str], AnalysisBranch] = {}
		self._view_snapshot: ViewSnapshot | None = None
		self._active_branch: AnalysisBranch | None = None
		self._lines: tuple[ExplorationLineResult, ...] = ()
		self._lines_branch: AnalysisBranch | None = None
		self._selected_line: ExplorationLineResult | None = None
		self._line_cursor = 0
		self._line_root_node_id: str | None = None
		self._lines_base_node_id: str | None = None

	@property
	def active_branch(self) -> AnalysisBranch | None:
		return self._active_branch

	@property
	def selected_line(self) -> ExplorationLineResult | None:
		return self._selected_line

	@property
	def line_cursor(self) -> int:
		return self._line_cursor

	def require_analyze(self) -> None:
		"""Recheck policy before any branch mutation or engine result is applied."""
		if self._can_analyze():
			return
		if self.mode_state.mode is InteractionMode.ANALYZE:
			self.mode_state.set_mode(
				InteractionMode.VIEW, can_analyze=self._can_analyze, can_play=self._can_play
			)
			self.restore_view()
			self._active_branch = None
		raise PolicyError("Analyze mode is not available for this source")

	def branch_for(self, source_session_id: str, source_position_id: str, root_fen: str) -> AnalysisBranch:
		key = (source_session_id, source_position_id)
		branch = self._branches.get(key)
		if branch is None:
			branch = AnalysisBranch(source_session_id, source_position_id, root_fen)
			self._branches[key] = branch
		return branch

	def set_mode(self, mode: InteractionMode | str) -> None:
		mode = InteractionMode(mode)
		if mode is InteractionMode.ANALYZE:
			self.require_analyze()
		if self.mode_state.mode is mode:
			if mode is InteractionMode.ANALYZE:
				fen, position_id = self._get_source_position()
				if (
					self._active_branch is None
					or self._active_branch.source_position_id != position_id
					or self._active_branch.root_fen != fen
				):
					self._view_snapshot = self._get_view_snapshot()
					self._activate_branch(self.branch_for(self.source_session_id, position_id, fen))
				self._show_branch_callback(self._active_branch)
			self._announce(format_interaction_mode(mode))
			return
		if mode is InteractionMode.ANALYZE:
			fen, position_id = self._get_source_position()
			self._view_snapshot = self._get_view_snapshot()
			self.mode_state.set_mode(
				mode, can_analyze=self._can_analyze, can_play=self._can_play
			)
			self._activate_branch(self.branch_for(self.source_session_id, position_id, fen))
			self._show_branch_callback(self._active_branch)
		elif mode is InteractionMode.VIEW:
			self.mode_state.set_mode(mode, can_analyze=self._can_analyze, can_play=self._can_play)
			self.restore_view()
			self._active_branch = None
		else:
			self.mode_state.set_mode(mode, can_analyze=self._can_analyze, can_play=self._can_play)
			self.restore_view()
			self._active_branch = None
		self._announce(format_interaction_mode(mode))

	def _activate_branch(self, branch: AnalysisBranch) -> None:
		self._active_branch = branch
		if self._lines_branch is not branch:
			self.clear_exploration_lines()
		self._line_root_node_id = branch.current_node_id

	def restore_view(self) -> ViewSnapshot | None:
		if self._view_snapshot is not None:
			self._restore_view_callback(self._view_snapshot)
		return self._view_snapshot

	def set_exploration_lines(self, lines: ExplorationResult | tuple[ExplorationLineResult, ...]) -> None:
		if isinstance(lines, ExplorationResult):
			if self._active_branch is None or lines.source_position_id != self._active_branch.position_id:
				return
			self._lines = lines.lines
			self._lines_base_node_id = self._active_branch.current_node_id
		else:
			self._lines = tuple(lines)
			self._lines_base_node_id = self._active_branch.current_node_id if self._active_branch else None
		self._selected_line = None
		self._line_cursor = 0
		self._lines_branch = self._active_branch

	def clear_exploration_lines(self) -> None:
		self._lines = ()
		self._selected_line = None
		self._line_cursor = 0
		self._line_root_node_id = None
		self._lines_base_node_id = None
		self._lines_branch = None

	def select_line(self, rank: int) -> ExplorationLineResult:
		self.require_analyze()
		if not isinstance(rank, int) or rank < 1:
			raise ValueError("Select a line that is available in the latest exploration result")
		if self._active_branch is None:
			raise ValueError("Enter Analyze mode before selecting an engine line")
		self._selected_line = next(
			(line for line in self._lines if line.rank_path and line.rank_path[0] == rank), None
		)
		if self._selected_line is None:
			raise ValueError("Select a line that is available in the latest exploration result")
		if self._lines_base_node_id is None:
			self._active_branch.root()
		else:
			self._active_branch.select_node(self._lines_base_node_id)
		self._line_root_node_id = self._active_branch.current_node_id
		self._line_cursor = 0
		self._show_branch_callback(self._active_branch)
		return self._selected_line

	def next_line_move(self) -> str | None:
		self.require_analyze()
		if self._selected_line is None or self._active_branch is None:
			return None
		if self._line_cursor >= len(self._selected_line.san_moves):
			return None
		move = self._selected_line.san_moves[self._line_cursor]
		self._active_branch.push_notation(move, source="engine")
		self._line_cursor += 1
		self._show_branch_callback(self._active_branch)
		return move

	def previous_line_move(self) -> str | None:
		self.require_analyze()
		if self._selected_line is None or self._active_branch is None or self._line_cursor <= 0:
			return None
		move = self._selected_line.san_moves[self._line_cursor - 1]
		if self._active_branch.current_node.parent_node_id is not None:
			self._active_branch.parent()
		self._line_cursor -= 1
		self._show_branch_callback(self._active_branch)
		return move
