from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ..application.interaction_mode import InteractionMode, resolve_default_mode
from ..chess_core.board import MoveRecord
from ..engine.branch import AnalysisBranch
from ..engine.models import ExplorationLineResult, ExplorationResult, Variation
from ..policies.capabilities import PolicyError
from .analysis_workspace import AnalysisWorkspace
from .engine_line_viewer import EngineLineViewer


@dataclass(frozen=True)
class ViewSnapshot:
	source_session_id: str
	position_id: str
	fen: str
	selected_square: str
	white_at_bottom: bool
	following_live: bool = False


@dataclass(frozen=True)
class AnalysisAuthorizationState:
	hypothetical_editing_allowed: bool
	engine_recommendations_allowed: bool
	mode: InteractionMode


class AnalysisModeCoordinator:
	"""Coordinate View/Analyze/Play while composing independent persistent and temporary owners."""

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
		can_use_engine: Callable[[], bool] | None = None,
		analyze_denial: Callable[[], PolicyError] | None = None,
		engine_denial: Callable[[], PolicyError] | None = None,
		can_play: Callable[[], bool],
		announce_mode: Callable[[InteractionMode], None],
		show_engine_line: Callable[[EngineLineViewer], None] | None = None,
		get_source_session_id: Callable[[], str] | None = None,
	):
		if not source_session_id:
			raise ValueError("Source session identity must not be empty")
		self.source_session_id = source_session_id
		self._get_source_session_id = get_source_session_id or (lambda: self.source_session_id)
		self.mode_state = mode_state
		self._get_source_position = get_source_position
		self._get_view_snapshot = get_view_snapshot
		self._restore_view_callback = restore_view
		self._show_branch_callback = show_branch
		self._show_engine_line_callback = show_engine_line or (lambda _viewer: None)
		self._can_analyze = can_analyze
		self._can_use_engine = can_use_engine or can_analyze
		self._analyze_denial = analyze_denial
		self._engine_denial = engine_denial
		self._can_play = can_play
		self._announce_mode = announce_mode
		self.analysis_workspace = AnalysisWorkspace(source_session_id)
		self._view_snapshot: ViewSnapshot | None = None
		self._active_branch: AnalysisBranch | None = None
		self._engine_line_viewer: EngineLineViewer | None = None
		self._engine_line_origin_branch: AnalysisBranch | None = None
		self._engine_line_base_node_id: str | None = None

	@staticmethod
	def resolve_source_mode(
		intent: InteractionMode | str,
		*,
		play_ready: bool,
		can_analyze: bool,
	) -> InteractionMode:
		"""Resolve an incoming source's default mode without changing current workspace state."""
		return resolve_default_mode(intent, can_play=play_ready, can_analyze=can_analyze)

	@property
	def active_branch(self) -> AnalysisBranch | None:
		return self._active_branch

	@property
	def engine_line_viewer(self) -> EngineLineViewer | None:
		return self._engine_line_viewer

	@property
	def engine_line_origin_branch(self) -> AnalysisBranch | None:
		return self._engine_line_origin_branch

	@property
	def engine_line_base_node_id(self) -> str | None:
		return self._engine_line_base_node_id

	def owns_branch(self, branch: AnalysisBranch) -> bool:
		return self.analysis_workspace.owns_branch(branch)

	def reconcile_authorizations(self) -> AnalysisAuthorizationState:
		"""Apply current source policy to mode and cached engine-derived state."""
		hypothetical_allowed = self._can_analyze()
		engine_allowed = self._can_use_engine()
		if not engine_allowed:
			self.clear_engine_results()
		if not hypothetical_allowed and self.mode_state.mode is InteractionMode.ANALYZE:
			self.mode_state.set_mode(
				InteractionMode.VIEW,
				can_analyze=self._can_analyze,
				can_play=self._can_play,
			)
			self.restore_view()
			self._active_branch = None
		return AnalysisAuthorizationState(
			hypothetical_editing_allowed=hypothetical_allowed,
			engine_recommendations_allowed=engine_allowed,
			mode=self.mode_state.mode,
		)

	@property
	def selected_line(self) -> Variation | ExplorationLineResult | None:
		return self._engine_line_viewer.selected_line if self._engine_line_viewer else None

	@property
	def line_cursor(self) -> int:
		return self._engine_line_viewer.current_ply if self._engine_line_viewer else 0

	def require_engine_access(self) -> None:
		"""Recheck engine policy without requiring persistent Analyze mode."""
		if self._can_use_engine():
			return
		self.reconcile_authorizations()
		raise self._denial_error(
			self._engine_denial,
			"Engine analysis is not available for this source",
		)

	def require_analyze(self) -> None:
		"""Recheck policy before any persistent branch mutation or result attachment."""
		if self._can_analyze():
			return
		self.reconcile_authorizations()
		raise self._denial_error(
			self._analyze_denial,
			"Analyze mode is not available for this source",
		)

	def branch_for(self, source_session_id: str, source_position_id: str, root_fen: str) -> AnalysisBranch:
		if source_session_id != self._get_source_session_id():
			raise ValueError("Analysis branch source session does not match this workspace")
		return self.analysis_workspace.branch_for_source(source_session_id, source_position_id, root_fen)

	def set_mode(self, mode: InteractionMode | str) -> None:
		mode = InteractionMode(mode)
		if mode is InteractionMode.ANALYZE:
			self.require_analyze()
		elif mode is InteractionMode.PLAY and not self._can_play():
			raise PolicyError("Play mode requires a writable game session")
		if self.mode_state.mode is mode:
			if mode is InteractionMode.ANALYZE:
				fen, position_id = self._get_source_position()
				branch = self._active_branch
				if branch is None or branch.source_position_id != position_id or branch.root_fen != fen:
					self._view_snapshot = self._get_view_snapshot()
					branch = self.branch_for(self._get_source_session_id(), position_id, fen)
					self._activate_branch(branch)
				self._show_branch_callback(branch)
			self._announce_mode(mode)
			return
		if mode is InteractionMode.ANALYZE:
			fen, position_id = self._get_source_position()
			self._view_snapshot = self._get_view_snapshot()
			self.mode_state.set_mode(mode, can_analyze=self._can_analyze, can_play=self._can_play)
			branch = self.branch_for(self._get_source_session_id(), position_id, fen)
			self._activate_branch(branch)
			self._show_branch_callback(branch)
		elif mode is InteractionMode.VIEW:
			self.mode_state.set_mode(mode, can_analyze=self._can_analyze, can_play=self._can_play)
			self.restore_view()
			self._active_branch = None
		else:
			self.mode_state.set_mode(mode, can_analyze=self._can_analyze, can_play=self._can_play)
			self.restore_view()
			self._active_branch = None
			self.clear_exploration_lines()
		self._announce_mode(mode)

	def validate_mode(self, mode: InteractionMode | str) -> None:
		"""Check a transition without changing mode, branch, focus or pending work."""
		mode = InteractionMode(mode)
		if mode is InteractionMode.ANALYZE and not self._can_analyze():
			raise self._denial_error(
				self._analyze_denial,
				"Analyze mode is not available for this source",
			)
		if mode is InteractionMode.PLAY and not self._can_play():
			raise PolicyError("Play mode requires a writable game session")

	def can_analyze_current_source(self) -> bool:
		"""Return a fresh policy result for the source currently being installed by the workspace host."""
		return self._can_analyze()

	def availability_permissions(self) -> tuple[bool, str | None, bool, str | None]:
		"""Return fresh presentation decisions without reconciling or mutating workspace state."""
		can_edit = self._can_analyze()
		edit_reason = None if can_edit else self._denial_error(
			self._analyze_denial, "contextRestricted"
		).reason_code
		can_use_engine = self._can_use_engine()
		engine_reason = None if can_use_engine else self._denial_error(
			self._engine_denial, "contextRestricted"
		).reason_code
		return (
			can_edit,
			edit_reason.value if edit_reason is not None else (None if can_edit else "contextRestricted"),
			can_use_engine,
			engine_reason.value if engine_reason is not None else (None if can_use_engine else "contextRestricted"),
		)

	def clear_engine_results(self) -> None:
		"""Discard engine-derived state while retaining source positions and user branches."""
		self.analysis_workspace.clear_engine_results()
		self.clear_exploration_lines()

	@staticmethod
	def _denial_error(
		provider: Callable[[], PolicyError] | None,
		fallback: str,
	) -> PolicyError:
		if provider is not None:
			error = provider()
			if isinstance(error, PolicyError):
				return error
		return PolicyError(fallback)

	def replace_source(self, mode: InteractionMode | str) -> None:
		"""Bind the installed source; a last-moment revocation falls back safely to View."""
		mode = InteractionMode(mode)
		if (
			mode is InteractionMode.ANALYZE and not self._can_analyze()
			or mode is InteractionMode.PLAY and not self._can_play()
		):
			mode = InteractionMode.VIEW
		previous_mode = self.mode_state.mode
		self.clear_exploration_lines()
		self._active_branch = None
		self._view_snapshot = None
		try:
			self.mode_state.set_mode(mode, can_analyze=self._can_analyze, can_play=self._can_play)
		except PolicyError:
			# A concurrent policy change after the check must not leave the new reader half-installed.
			mode = InteractionMode.VIEW
			self.mode_state.set_mode(mode, can_analyze=self._can_analyze, can_play=self._can_play)
		if mode is InteractionMode.ANALYZE:
			fen, position_id = self._get_source_position()
			self._view_snapshot = self._get_view_snapshot()
			branch = self.branch_for(self._get_source_session_id(), position_id, fen)
			self._activate_branch(branch)
			self._show_branch_callback(branch)
		if mode is not previous_mode:
			self._announce_mode(mode)

	def activate_source_position(self) -> AnalysisBranch:
		"""Activate the persistent branch belonging to the displayed source position."""
		self.require_analyze()
		fen, position_id = self._get_source_position()
		branch = self.branch_for(self._get_source_session_id(), position_id, fen)
		self._activate_branch(branch)
		self._show_branch_callback(branch)
		return branch

	def _activate_branch(self, branch: AnalysisBranch) -> None:
		self._active_branch = branch
		if (
			self._engine_line_viewer is not None
			and self._engine_line_origin_branch is not branch
			and not (
				self._engine_line_origin_branch is None
				and self._engine_line_viewer.root_fen == branch.root_fen
			)
		):
			self.clear_exploration_lines()

	def restore_view(self) -> ViewSnapshot | None:
		if self._view_snapshot is not None:
			self._restore_view_callback(self._view_snapshot)
		return self._view_snapshot

	def set_engine_line_viewer(
		self,
		viewer: EngineLineViewer,
		*,
		origin_branch: AnalysisBranch | None = None,
		base_node_id: str | None = None,
	) -> None:
		self._engine_line_viewer = viewer
		self._engine_line_origin_branch = origin_branch
		self._engine_line_base_node_id = base_node_id

	def set_exploration_lines(
		self,
		lines: ExplorationResult | Sequence[Variation | ExplorationLineResult],
		*,
		root_fen: str | None = None,
		position_id: str | None = None,
		origin_branch: AnalysisBranch | None = None,
		base_node_id: str | None = None,
	) -> None:
		if isinstance(lines, ExplorationResult):
			line_values: Sequence[Variation | ExplorationLineResult] = lines.lines
			position_id = lines.source_position_id
		else:
			line_values = tuple(lines)
		if origin_branch is None and self.mode_state.mode is InteractionMode.ANALYZE:
			origin_branch = self._active_branch
		if root_fen is None or position_id is None:
			if origin_branch is not None:
				root_fen = root_fen or origin_branch.current_fen
				position_id = position_id or origin_branch.position_id
				base_node_id = base_node_id or origin_branch.current_node_id
			else:
				source_fen, source_position_id = self._get_source_position()
				root_fen = root_fen or source_fen
				position_id = position_id or source_position_id
		if not line_values:
			self.clear_exploration_lines()
			return
		viewer = self._engine_line_viewer
		if viewer is None:
			viewer = EngineLineViewer(root_fen, line_values, position_id)
		else:
			viewer.replace_lines(root_fen, line_values, position_id)
		self.set_engine_line_viewer(viewer, origin_branch=origin_branch, base_node_id=base_node_id)

	def clear_exploration_lines(self) -> None:
		self._engine_line_viewer = None
		self._engine_line_origin_branch = None
		self._engine_line_base_node_id = None

	def select_line(self, rank: int) -> Variation | ExplorationLineResult:
		self.require_engine_access()
		viewer = self._require_engine_line_viewer()
		viewer.select_line(rank)
		self._show_engine_line_callback(viewer)
		return viewer.selected_line

	def continue_preview(self, viewer: EngineLineViewer) -> AnalysisBranch:
		"""Create an editable branch containing only the preview moves the user reached."""
		self.require_analyze()
		if viewer is not self._engine_line_viewer:
			raise ValueError("The engine preview is no longer active")
		branch = self._active_branch
		if branch is None or not self.analysis_workspace.owns_branch(branch):
			raise ValueError("The hypothetical analysis branch is unavailable")
		if self._engine_line_origin_branch is branch:
			base_node_id = self._engine_line_base_node_id
		elif branch.root_fen == viewer.root_fen:
			base_node_id = branch.root_node.node_id
		elif branch.current_fen == viewer.root_fen:
			base_node_id = branch.current_node_id
		else:
			raise ValueError("The engine preview belongs to a different analysis position")
		self.analysis_workspace.continue_preview(branch, viewer, base_node_id=base_node_id)
		self.clear_exploration_lines()
		self._show_branch_callback(branch)
		return branch

	def next_line_move(self) -> MoveRecord | None:
		self.require_engine_access()
		viewer = self._engine_line_viewer
		if viewer is None:
			return None
		move = viewer.move_forward()
		if move is not None:
			self._show_engine_line_callback(viewer)
		return viewer.current_move

	def previous_line_move(self) -> MoveRecord | None:
		self.require_engine_access()
		viewer = self._engine_line_viewer
		if viewer is None or viewer.current_ply <= 0:
			return None
		undone = viewer.current_move
		move = viewer.move_backward()
		if move is not None:
			self._show_engine_line_callback(viewer)
		return undone

	def _require_engine_line_viewer(self) -> EngineLineViewer:
		if self._engine_line_viewer is None:
			raise ValueError("No engine line is available")
		return self._engine_line_viewer
