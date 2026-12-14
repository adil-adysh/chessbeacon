import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from uuid import uuid4

from ..chess_core.board import BoardState, MoveRecord, resolve_move_notation
from ..chess_core.move_line import describe_uci_line
from ..engine.branch import AnalysisBranch, AnalysisNode
from ..policies.capabilities import Capability, GameContext, PolicyError
from .analysis_modes import AnalysisModeCoordinator
from .commands import BoardCommand, CommandKind, CommandResult, NavigationEffect
from .diagnostics import DiagnosticEvent, DiagnosticKind, DiagnosticSink, record_diagnostic
from .exploration_dsl import ExplorationRequest
from .inspection_spec import InspectionQuery, InspectionResult, build_inspection_query
from .interaction_mode import InteractionMode
from .line_document import LineHistory
from .position_sources import HistoryNavigator, HistoryState, MoveSubmitter, PositionReader
from .sound_events import FeedbackOrigin
from .spatial_dsl import SpatialQuery

log = logging.getLogger(__name__)
from .workspace import (
	DisplayKind,
	PositionFailure,
	PositionReadiness,
	PositionRef,
	PositionState,
	PositionUnavailable,
	ReadyPosition,
	WaitingForPosition,
	WorkspaceAvailability,
	WorkspaceClosed,
	WorkspaceEvent,
	WorkspaceEventKind,
	WorkspaceLifecycleEvent,
	WorkspaceOperation,
	WorkspaceSnapshot,
	WorkspaceSourceBinding,
)

_CommandOutcome = bool | CommandResult
_WorkspaceListener = Callable[[WorkspaceLifecycleEvent], None]
_SourcePositionCallback = Callable[[BoardCommand, PositionRef, bool], None]


@dataclass(frozen=True)
class PreparedSourceTransition:
	"""A validated source replacement that has not changed workspace state yet."""

	binding: WorkspaceSourceBinding
	default_mode: InteractionMode
	on_position_changed: _SourcePositionCallback | None = None


class BoardWorkspaceSession:
	"""Shared application dispatch for mode, analysis-branch and staged-line commands."""

	def __init__(
		self,
		workspace_id: str,
		analysis_modes: AnalysisModeCoordinator,
		*,
		snapshot_provider: Callable[[int], WorkspaceSnapshot],
		before_mode_change: Callable[[InteractionMode], None],
		before_branch_change: Callable[[], None],
		on_branch_position_changed: Callable[[AnalysisNode], None],
		start_exploration: Callable[[str, ExplorationRequest], _CommandOutcome],
		request_branch_analysis: Callable[[str, int], _CommandOutcome],
		cycle_engine_variation: Callable[[bool], _CommandOutcome],
		stop_analysis: Callable[[], _CommandOutcome],
		format_line_summary: Callable[[object], str],
		format_inspection: Callable[[str, InspectionQuery | SpatialQuery], InspectionResult | str],
		format_line_details: Callable[[object], str],
		format_branch_choices: Callable[[tuple[MoveRecord, ...]], str],
		fallback: Callable[[BoardCommand], _CommandOutcome],
		position_reader: PositionReader | None = None,
		history_navigator: HistoryNavigator | None = None,
		on_source_position_changed: Callable[[BoardCommand, PositionRef, bool], None] | None = None,
		move_submitter: MoveSubmitter | None = None,
		policy_revision: Callable[[], int] | None = None,
		diagnostic_sink: DiagnosticSink | None = None,
		leave_line_preview: Callable[[], bool] | None = None,
		line_history: Callable[[], LineHistory] | None = None,
		engine_position_id_provider: Callable[[], str] | None = None,
		position_readiness: Callable[[], PositionReadiness] | None = None,
	):
		if not workspace_id.strip():
			raise ValueError("Workspace identity must not be empty")
		self.workspace_id = workspace_id
		self.analysis_modes = analysis_modes
		self._snapshot_provider = snapshot_provider
		self._before_mode_change = before_mode_change
		self._before_branch_change = before_branch_change
		self._on_branch_position_changed = on_branch_position_changed
		self._start_exploration = start_exploration
		self._request_branch_analysis = request_branch_analysis
		self._cycle_engine_variation = cycle_engine_variation
		self._stop_analysis = stop_analysis
		self._format_line_summary = format_line_summary
		self._format_inspection = format_inspection
		self._format_line_details = format_line_details
		self._format_branch_choices = format_branch_choices
		self._fallback = fallback
		self._position_reader = position_reader
		self._history_navigator = history_navigator
		self._on_source_position_changed = on_source_position_changed
		self._move_submitter = move_submitter
		self._policy_revision = policy_revision or (lambda: 0)
		if (history_navigator is not None or move_submitter is not None) and position_reader is None:
			raise ValueError("Source operations require a position reader")
		self._diagnostic_sink = diagnostic_sink
		self._leave_line_preview = leave_line_preview
		self._line_history = line_history
		self._engine_position_id_provider = engine_position_id_provider
		self._position_readiness = position_readiness or (lambda: PositionReadiness.READY)
		self._default_mode_intent = InteractionMode.VIEW
		self._source_play_ready = False
		self._revision = 0
		self._listeners: list[_WorkspaceListener] = []
		self._closed = False

	def dispatch(self, command: BoardCommand) -> CommandResult:
		"""Execute one parsed command and publish its outcome with the resulting snapshot."""
		correlation_id = uuid4().hex
		if self._closed:
			record_diagnostic(
				self._diagnostic_sink,
				DiagnosticEvent(
					DiagnosticKind.COMMAND_COMPLETED,
					correlation_id=correlation_id,
					operation="board_command",
					outcome="rejected",
					reason_code="workspace_closed",
				),
			)
			return CommandResult(False, False, "Workspace is closed")
		readiness = self.readiness
		if readiness is not PositionReadiness.READY:
			record_diagnostic(
				self._diagnostic_sink,
				DiagnosticEvent(
					DiagnosticKind.COMMAND_COMPLETED,
					correlation_id=correlation_id,
					operation="board_command",
					outcome="rejected",
					reason_code="position_unavailable",
				),
			)
			return CommandResult(False, False, self._position_unavailable_message(readiness))
		before_source = self.snapshot().source_position
		reason_code = None
		try:
			command = self._resolve_board_navigation(command)
			result = self._dispatch_common(command)
			if result is None:
				result = self._navigate_source(command)
				if result is None:
					result = self._as_result(self._fallback(command))
		except PolicyError as error:
			reason_code = error.reason_code.value if error.reason_code is not None else None
			result = CommandResult(False, False, str(error))
		except (RuntimeError, ValueError) as error:
			result = CommandResult(False, False, str(error))
		self._revision += 1
		snapshot = self.snapshot()
		event = WorkspaceEvent(snapshot, WorkspaceEventKind.COMMAND_COMPLETED, result)
		if (
			before_source.source_id != snapshot.source_position.source_id
			or before_source.cursor_id != snapshot.source_position.cursor_id
			or before_source.revision != snapshot.source_position.revision
		):
			record_diagnostic(
				self._diagnostic_sink,
				DiagnosticEvent(
					DiagnosticKind.SOURCE_CHANGED,
					correlation_id=correlation_id,
					operation="source_navigation",
					outcome="changed",
				),
			)
		record_diagnostic(
			self._diagnostic_sink,
			DiagnosticEvent(
				DiagnosticKind.COMMAND_COMPLETED,
				correlation_id=correlation_id,
				operation="board_command",
				outcome="accepted" if result.accepted else "rejected",
				reason_code=reason_code,
			),
		)
		self._publish(event)
		return result

	@property
	def readiness(self) -> PositionReadiness:
		"""Report whether this workspace can currently present a chess position."""
		return PositionReadiness(self._position_readiness())

	def position_state(self) -> PositionState:
		"""Return the explicit readiness union: ready snapshot, waiting, or failure."""
		readiness = self.readiness
		if readiness is PositionReadiness.READY:
			return ReadyPosition(self.snapshot())
		if readiness is PositionReadiness.FAILED:
			return PositionFailure(
				self.workspace_id,
				self._revision,
				"The position for this activity is unavailable.",
				retryable=True,
			)
		return WaitingForPosition(self.workspace_id, self._revision, "waitingForPosition")

	def snapshot(self) -> WorkspaceSnapshot:
		"""Return the current immutable source/display state at this workspace revision."""
		readiness = self.readiness
		if readiness is not PositionReadiness.READY:
			raise PositionUnavailable(self.workspace_id, readiness)
		snapshot = self._snapshot_provider(self._revision)
		if snapshot.workspace_id != self.workspace_id or snapshot.revision != self._revision:
			raise ValueError("Snapshot provider returned a different workspace identity or revision")
		if self._position_reader is not None:
			position = self._position_reader.current_position
			display = snapshot.display_position
			if display.kind is DisplayKind.SOURCE:
				display = replace(display, position=position)
			snapshot = replace(snapshot, source_position=position, display_position=display)
		return snapshot

	@property
	def history_state(self) -> HistoryState | None:
		"""Return the active source navigator's validated bounds, if it has any."""
		if self._history_navigator is None:
			return None
		return self._history_navigator.history_state

	def availability(self) -> WorkspaceAvailability:
		"""Project current affordances for UI rendering; this snapshot does not authorize actions.

		The projection is answerable before a position exists; rendering must never
		discover unavailability by asking for the missing position.
		"""
		readiness = self.readiness
		policy_revision = self._policy_revision()
		if readiness is not PositionReadiness.READY:
			reason = (
				"positionUnavailable"
				if readiness is PositionReadiness.FAILED
				else "waitingForPosition"
			)
			return WorkspaceAvailability(
				self.workspace_id,
				None,
				policy_revision,
				self.analysis_modes.mode_state.mode,
				frozenset(),
				tuple((operation, reason) for operation in WorkspaceOperation),
				readiness,
			)
		snapshot = self.snapshot()
		position = snapshot.source_position
		operations = {WorkspaceOperation.BOARD_NAVIGATION}
		denials: dict[WorkspaceOperation, str] = {}
		reader = self._position_reader
		if reader is not None and Capability.SOURCE_HISTORY_NAVIGATION in reader.capabilities:
			if self._history_navigator is None:
				denials[WorkspaceOperation.HISTORY_NAVIGATION] = "sourceCapabilityUnavailable"
			elif self._history_navigator.history_state.available:
				operations.add(WorkspaceOperation.HISTORY_NAVIGATION)
			else:
				denials[WorkspaceOperation.HISTORY_NAVIGATION] = "sourceHistoryUnavailable"
		elif reader is not None:
			denials[WorkspaceOperation.HISTORY_NAVIGATION] = "sourceCapabilityUnavailable"
		can_edit, edit_reason, can_engine, engine_reason = self.analysis_modes.availability_permissions()
		if can_edit and snapshot.mode is InteractionMode.ANALYZE:
			operations.add(WorkspaceOperation.HYPOTHETICAL_EDITING)
		elif snapshot.mode is not InteractionMode.ANALYZE:
			denials[WorkspaceOperation.HYPOTHETICAL_EDITING] = "interactionModeRestricted"
		else:
			denials[WorkspaceOperation.HYPOTHETICAL_EDITING] = edit_reason or "contextRestricted"
		if can_engine and snapshot.mode is not InteractionMode.PLAY:
			operations.add(WorkspaceOperation.ENGINE_ANALYSIS)
		elif snapshot.mode is InteractionMode.PLAY:
			denials[WorkspaceOperation.ENGINE_ANALYSIS] = "interactionModeRestricted"
		else:
			denials[WorkspaceOperation.ENGINE_ANALYSIS] = engine_reason or "contextRestricted"
		if self.analysis_modes.mode_state.mode is not InteractionMode.PLAY:
			denials[WorkspaceOperation.REAL_MOVE] = "interactionModeRestricted"
		elif reader is None or self._move_submitter is None or Capability.MOVE_SUBMISSION not in reader.capabilities:
			denials[WorkspaceOperation.REAL_MOVE] = "sourceCapabilityUnavailable"
		elif not reader.move_writable or snapshot.display_position.kind is not DisplayKind.SOURCE:
			denials[WorkspaceOperation.REAL_MOVE] = "positionNotWritable"
		else:
			operations.add(WorkspaceOperation.REAL_MOVE)
		return WorkspaceAvailability(
			self.workspace_id,
			position,
			self._policy_revision(),
			snapshot.mode,
			frozenset(operations),
			tuple(denials.items()),
			PositionReadiness.READY,
		)

	def current_source_binding(self) -> WorkspaceSourceBinding:
		"""Return the binding currently installed, for rollback and diagnostics."""
		return WorkspaceSourceBinding(
			self._position_reader,
			history_navigator=self._history_navigator,
			move_submitter=self._move_submitter,
			default_mode_intent=self._default_mode_intent,
			play_ready=self._source_play_ready,
		)

	def prepare_source(
		self,
		binding: WorkspaceSourceBinding,
		*,
		on_position_changed: _SourcePositionCallback | None = None,
	) -> PreparedSourceTransition:
		"""Validate a candidate source completely without changing workspace state.

		Every rejection here happens before mode hooks, branch invalidation or
		revision changes, so the previous binding remains the installed one.
		"""
		if self._closed:
			raise RuntimeError("Workspace is closed")
		if not isinstance(binding, WorkspaceSourceBinding):
			raise TypeError("binding must be a WorkspaceSourceBinding")
		self._validate_source_binding(binding)
		default_mode = AnalysisModeCoordinator.resolve_source_mode(
			binding.default_mode_intent,
			play_ready=binding.play_ready,
			can_analyze=self.analysis_modes.can_analyze_current_source(),
		)
		self.analysis_modes.validate_mode(default_mode)
		return PreparedSourceTransition(binding, default_mode, on_position_changed)

	def commit_source(self, prepared: PreparedSourceTransition) -> None:
		"""Install a prepared transition and publish the committed state."""
		if self._closed:
			raise RuntimeError("Workspace is closed")
		if not isinstance(prepared, PreparedSourceTransition):
			raise TypeError("prepared must be a PreparedSourceTransition")
		# A freshly prepared transition may have aged while the caller awaited
		# another operation; revalidate the complete binding before committing.
		self._validate_source_binding(prepared.binding)
		reader = prepared.binding.reader
		self._before_branch_change()
		self._before_mode_change(prepared.default_mode)
		self._position_reader = reader
		self._history_navigator = prepared.binding.history_navigator
		self._on_source_position_changed = prepared.on_position_changed
		self._move_submitter = prepared.binding.move_submitter
		self._default_mode_intent = prepared.binding.default_mode_intent
		self._source_play_ready = prepared.binding.play_ready
		self.analysis_modes.replace_source(prepared.default_mode)
		self._revision += 1
		if self.readiness is not PositionReadiness.READY:
			record_diagnostic(
				self._diagnostic_sink,
				DiagnosticEvent(
					DiagnosticKind.SOURCE_CHANGED,
					operation="set_position_source",
					outcome="waiting",
					reason_code="position_unavailable",
				),
			)
			return
		self._publish(WorkspaceEvent(self.snapshot(), WorkspaceEventKind.STATE_CHANGED))

	def _validate_source_binding(self, binding: WorkspaceSourceBinding) -> None:
		"""Reject a source whose reader, identity, intent or readiness changed."""
		reader = binding.reader
		if reader is None:
			return
		position = reader.current_position
		if position.source_id != reader.source_identity:
			raise ValueError("Source position identity does not match its reader")
		if reader.default_mode_intent is not binding.default_mode_intent:
			raise ValueError("Source default mode intent changed before binding")
		if reader.play_ready is not binding.play_ready:
			raise ValueError("Source play readiness changed before binding")

	def set_position_source(
		self,
		binding: WorkspaceSourceBinding,
		*,
		on_position_changed: Callable[[BoardCommand, PositionRef, bool], None] | None = None,
	) -> WorkspaceSourceBinding | None:
		"""Replace all source ports transactionally after validating identity, readiness and mode."""
		previous = self.current_source_binding()
		self.commit_source(self.prepare_source(binding, on_position_changed=on_position_changed))
		return previous

	def submit_real_move(self, uci: str, *, expected_position: PositionRef | None = None) -> str:
		"""Submit a real move through the active source owner from the current display position."""
		if self._closed:
			raise RuntimeError("Workspace is closed")
		if self.analysis_modes.mode_state.mode is not InteractionMode.PLAY:
			raise ValueError("Real moves can be submitted only in Play mode")
		if self._position_reader is None or self._move_submitter is None:
			raise ValueError("The active source does not accept real moves")
		snapshot = self.snapshot()
		if expected_position is not None and expected_position != snapshot.source_position:
			raise ValueError("Position changed before the move was submitted")
		if snapshot.display_position.kind is not DisplayKind.SOURCE:
			raise ValueError("Real moves can be submitted only from the source position")
		return self._move_submitter.submit_move(uci, snapshot.source_position)

	def _resolve_board_navigation(self, command: BoardCommand) -> BoardCommand:
		kind = command.kind
		if kind not in (CommandKind.PREVIOUS_BOARD_MOVE, CommandKind.NEXT_BOARD_MOVE):
			return command
		backward = kind is CommandKind.PREVIOUS_BOARD_MOVE
		branch = self.analysis_modes.active_branch
		if (
			self.analysis_modes.mode_state.mode is InteractionMode.ANALYZE
			and branch is not None
			and (branch.current_node.parent_node_id is not None or branch.current_node.child_ids)
		):
			return BoardCommand(CommandKind.ANALYSIS_UNDO if backward else CommandKind.ANALYSIS_REDO)
		return BoardCommand(CommandKind.PREVIOUS_MOVE if backward else CommandKind.NEXT_MOVE)

	def _navigate_source(self, command: BoardCommand) -> CommandResult | None:
		if self._history_navigator is None:
			return None
		kind = command.kind
		if kind is None:
			return None
		method_name = {
			CommandKind.PREVIOUS_MOVE: "previous_position",
			CommandKind.NEXT_MOVE: "next_position",
			CommandKind.FIRST_POSITION: "first_position",
			CommandKind.LATEST_POSITION: "latest_position",
			CommandKind.RETURN_LIVE: "return_to_live",
		}.get(kind)
		if method_name is None:
			return None
		if self._position_reader is None:
			return CommandResult(False, False, "The source position reader is unavailable.")
		history = self._history_navigator.history_state
		returning_to_spectator_live = (
			kind is CommandKind.RETURN_LIVE
			and history.live_available
			and self._position_reader.policy_context is GameContext.LIVE_SPECTATOR
		)
		if kind is CommandKind.RETURN_LIVE and history.live_available and history.following_live:
			raw_snapshot = self._snapshot_provider(self._revision)
			source_position = self._position_reader.current_position
			displaying_live = (
				raw_snapshot.display_position.kind is DisplayKind.SOURCE
				and raw_snapshot.display_position.position.fen == source_position.fen
				and raw_snapshot.mode is not InteractionMode.ANALYZE
				and self.analysis_modes.engine_line_viewer is None
			)
			if returning_to_spectator_live:
				if displaying_live:
					return self._navigation_outcome(True, False, "Following the latest live position.")
				self._show_spectator_live(command, was_following_live=True)
				return self._navigation_outcome(True, True)
			is_online_source = (
				self._position_reader.policy_context is GameContext.ACTIVE_COMPETITIVE_GAME
				and Capability.MOVE_SUBMISSION in self._position_reader.capabilities
			)
			needs_play_recovery = (
				is_online_source
				and raw_snapshot.mode is InteractionMode.VIEW
				and self._position_reader.play_ready
			)
			if displaying_live and not needs_play_recovery:
				return self._navigation_outcome(True, False, "Following the latest live position.")
			self._before_branch_change()
			self.analysis_modes.clear_exploration_lines()
			if raw_snapshot.mode is InteractionMode.ANALYZE:
				target_mode = (
					InteractionMode.PLAY
					if is_online_source and self._position_reader.play_ready
					else InteractionMode.VIEW
				)
				self._change_mode(target_mode)
			elif needs_play_recovery:
				self._change_mode(InteractionMode.PLAY)
			return self._navigation_outcome(True, True, "Following the latest live position.")
		can_navigate = {
			CommandKind.PREVIOUS_MOVE: history.can_previous,
			CommandKind.NEXT_MOVE: history.can_next,
			CommandKind.FIRST_POSITION: history.available and history.current_index > 0,
			CommandKind.LATEST_POSITION: history.can_latest_history,
			CommandKind.RETURN_LIVE: history.can_return_to_live,
		}[kind]
		was_following_live = history.following_live
		if not can_navigate or not getattr(self._history_navigator, method_name)():
			message = {
				CommandKind.PREVIOUS_MOVE: "At the beginning of game history.",
				CommandKind.NEXT_MOVE: "At the end of game history.",
				CommandKind.FIRST_POSITION: "The first history position is unavailable.",
				CommandKind.LATEST_POSITION: "The latest history position is unavailable.",
				CommandKind.RETURN_LIVE: "The latest live position is unavailable.",
			}[kind]
			origin = FeedbackOrigin.HISTORY if kind in (CommandKind.PREVIOUS_MOVE, CommandKind.NEXT_MOVE) else None
			return self._navigation_outcome(False, False, message, origin=origin)
		if returning_to_spectator_live:
			self._show_spectator_live(command, was_following_live)
			return self._navigation_outcome(True, True)
		self._before_branch_change()
		position = self._position_reader.current_position
		if self._on_source_position_changed is not None:
			self._on_source_position_changed(command, position, was_following_live)
		is_online_source = (
			self._position_reader.policy_context is GameContext.ACTIVE_COMPETITIVE_GAME
			and Capability.MOVE_SUBMISSION in self._position_reader.capabilities
		)
		if is_online_source:
			following_live = self._history_navigator.history_state.following_live
			mode = self.analysis_modes.mode_state.mode
			if mode is InteractionMode.PLAY and (not following_live or not self._position_reader.play_ready):
				self._change_mode(InteractionMode.VIEW)
			elif (
				mode is InteractionMode.VIEW
				and following_live
				and kind == CommandKind.RETURN_LIVE
				and self._position_reader.play_ready
			):
				self._change_mode(InteractionMode.PLAY)
		if self.analysis_modes.mode_state.mode is InteractionMode.ANALYZE:
			try:
				self.analysis_modes.activate_source_position()
			except PolicyError:
				if self.analysis_modes.mode_state.mode is InteractionMode.ANALYZE:
					self._change_mode(InteractionMode.VIEW)
		origin = FeedbackOrigin.HISTORY if kind in (CommandKind.PREVIOUS_MOVE, CommandKind.NEXT_MOVE) else None
		return self._navigation_outcome(True, True, origin=origin)

	def _show_spectator_live(self, command: BoardCommand, was_following_live: bool) -> None:
		self._before_branch_change()
		self.analysis_modes.clear_exploration_lines()
		if self.analysis_modes.mode_state.mode is InteractionMode.ANALYZE:
			self._change_mode(InteractionMode.VIEW)
		if self._on_source_position_changed is not None and self._position_reader is not None:
			self._on_source_position_changed(command, self._position_reader.current_position, was_following_live)

	def subscribe(self, listener: _WorkspaceListener) -> Callable[[], None]:
		"""Subscribe to command and lifecycle events; return an idempotent unsubscribe action."""
		if self._closed:
			return lambda: None
		self._listeners.append(listener)
		active = True

		def unsubscribe() -> None:
			nonlocal active
			if active:
				active = False
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def close(self) -> None:
		"""Retire the workspace without reading the position source.

		Closing is idempotent and safe for a workspace that never received a
		position: the lifecycle event carries identity and revision only, while a
		failing pre-close hook is reported and cannot skip the remaining cleanup.
		"""
		if self._closed:
			return
		try:
			self._before_mode_change(InteractionMode.VIEW)
		except Exception:
			log.exception("Workspace %s failed to leave its analysis mode while closing", self.workspace_id)
		finally:
			self._closed = True
			self._revision += 1
			try:
				self._publish(WorkspaceClosed(self.workspace_id, self._revision))
			finally:
				record_diagnostic(
					self._diagnostic_sink,
					DiagnosticEvent(
						DiagnosticKind.WORKSPACE_CLOSED,
						operation="close",
						outcome="closed",
					),
				)
				self._listeners.clear()

	def _position_unavailable_message(self, readiness: PositionReadiness) -> str:
		if readiness is PositionReadiness.FAILED:
			return "The position for this activity is unavailable."
		return "Waiting for this activity's position."

	def _dispatch_common(self, command: BoardCommand) -> CommandResult | None:
		name = command.name
		if name == "move":
			hypothetical_move = self._dispatch_hypothetical_move(command)
			if hypothetical_move is not None:
				return hypothetical_move
		if name == CommandKind.INSPECT.value or name.startswith("inspect_"):
			query = command.spatial_query or command.inspection
			if query is None:
				action = name.removeprefix("inspect_") if name.startswith("inspect_") else (command.argument or "")
				args = command.inspection_squares or ((command.argument,) if command.argument is not None and not name.startswith("inspect_") else ())
				query = build_inspection_query(action, args, details=command.details)
			fen = self.snapshot().display_position.position.fen
			raw = self._format_inspection(fen, query)
			inspection = raw if isinstance(raw, InspectionResult) else InspectionResult(summary=str(raw))
			open_report = query.details or command.details
			return CommandResult(
				True,
				True,
				inspection.summary,
				report=inspection.to_report() if open_report else None,
			)
		if (
			name == "move"
			and self.analysis_modes.mode_state.mode is InteractionMode.PLAY
			and self._move_submitter is not None
			and not getattr(self._move_submitter, "requires_worker", False)
		):
			if command.argument is None:
				return CommandResult(False, False, "Move notation is required.")
			expected_position = self.snapshot().source_position
			board = BoardState(expected_position.fen).board
			move = resolve_move_notation(board, command.argument)
			request_id = self.submit_real_move(move.uci(), expected_position=expected_position)
			move_was_accepted = getattr(self._position_reader, "move_was_accepted", None)
			if callable(move_was_accepted) and move_was_accepted(request_id) is False:
				return CommandResult(False, False)
			if self.snapshot().source_position == expected_position:
				# An unchanged source means this owner did not apply the request.
				return CommandResult(False, False)
			# The owning session event announces the accepted move; avoid duplicate SAN speech.
			return CommandResult(True, True)
		if name in {"move", "analysis_engine_move"} and self.analysis_modes.mode_state.mode is InteractionMode.ANALYZE:
			branch = self.analysis_modes.active_branch
			if branch is None:
				return CommandResult(False, False, "Analysis branch is unavailable for this position.")
			if self.snapshot().display_position.kind is DisplayKind.ENGINE_PREVIEW:
				return CommandResult(False, False, "Engine variations are read only.")
			if command.argument is None:
				return CommandResult(False, False, "Move notation is required.")
			self._require_valid_branch_context()
			self.analysis_modes.require_analyze()
			if name == "analysis_engine_move":
				node = self.analysis_modes.analysis_workspace.apply_engine_move(branch, command.argument)
			else:
				node = self.analysis_modes.analysis_workspace.apply_move(branch, command.argument)
			self._before_branch_change()
			self.analysis_modes.clear_exploration_lines()
			self._on_branch_position_changed(node)
			return CommandResult(True, True, move=self._node_move(branch, node))
		if name in {"mode_view", "mode_analyze", "mode_play"}:
			mode = {
				"mode_view": InteractionMode.VIEW,
				"mode_analyze": InteractionMode.ANALYZE,
				"mode_play": InteractionMode.PLAY,
			}[name]
			self._change_mode(mode)
			return CommandResult(True, True)
		if name in ("analysis_line", "analysis_nextline", "analysis_lines"):
			if self.analysis_modes.mode_state.mode not in {InteractionMode.VIEW, InteractionMode.ANALYZE}:
				return CommandResult(False, False, "Engine lines can be inspected in View or Analyze mode.")
			self.analysis_modes.require_engine_access()
			if self.analysis_modes.mode_state.mode is InteractionMode.ANALYZE:
				self._require_valid_branch_context()
			if command.exploration is None:
				return CommandResult(False, False, "Enter a valid exploration command, such as line 2>1(2).")
			try:
				command.exploration.validate(multiple=name == "analysis_lines")
			except ValueError as error:
				return CommandResult(False, False, str(error))
			return self._as_result(self._start_exploration(name, command.exploration))
		if name == "analysis_return_line":
			if self._leave_line_preview is None or not self._leave_line_preview():
				return CommandResult(False, False, "The board is already at its starting position.")
			return CommandResult(True, True)
		if name == "analysis_select_line":
			if self.analysis_modes.mode_state.mode not in {InteractionMode.VIEW, InteractionMode.ANALYZE}:
				return CommandResult(False, False, "Engine lines can be inspected in View or Analyze mode.")
			self.analysis_modes.require_engine_access()
			viewer = self.analysis_modes.engine_line_viewer
			if viewer is None:
				return CommandResult(False, False, "Explore a line first, for example lines 4(4).")
			self._require_valid_engine_line_context()
			rank_text = (command.argument or "").strip()
			try:
				rank = int(rank_text) if rank_text else viewer.selected_rank
			except ValueError:
				return CommandResult(
					False,
					False,
					"Choose a returned line by number, for example selectline 1.",
				)
			line = self.analysis_modes.select_line(rank)
			log.debug(
				"selectline dispatch: rank=%r lines=%d selected=%r moves=%d type=%s",
				rank,
				len(viewer.lines),
				getattr(viewer, "selected_rank", None),
				len(line.uci_moves),
				type(line).__name__,
			)
			return CommandResult(True, True, self._format_line_summary(line))
		if name == "analysis_read_line":
			if self.analysis_modes.mode_state.mode not in {InteractionMode.VIEW, InteractionMode.ANALYZE}:
				return CommandResult(False, False, "Engine lines can be read in View or Analyze mode.")
			self.analysis_modes.require_engine_access()
			line = self.analysis_modes.selected_line
			viewer = self.analysis_modes.engine_line_viewer
			if line is None or viewer is None:
				return CommandResult(False, False, "No engine line is selected.")
			self._require_valid_engine_line_context()
			if command.argument == "details":
				return CommandResult(True, True, self._format_line_details(line))
			line_moves = tuple(viewer.selected_san_moves)
			history = self._line_history() if self._line_history is not None else LineHistory()
			return CommandResult(
				True,
				True,
				" ".join(line_moves),
				document=history.followed_by(line_moves),
			)
		if name == "analysis_insert_line":
			if self.analysis_modes.mode_state.mode is not InteractionMode.ANALYZE:
				return CommandResult(False, False, "Enter Analyze mode before inserting an engine line.")
			self.analysis_modes.require_analyze()
			self._require_valid_branch_context()
			self._require_valid_engine_line_context()
			branch = self.analysis_modes.active_branch
			viewer = self.analysis_modes.engine_line_viewer
			if branch is None or viewer is None:
				return CommandResult(False, False, "No engine line is selected.")
			if self.analysis_modes.engine_line_origin_branch is branch:
				base_node_id = self.analysis_modes.engine_line_base_node_id
			elif (
				self.analysis_modes.engine_line_origin_branch is None
				and viewer.source_position_id == branch.source_position_id
				and viewer.root_fen == branch.root_fen
			):
				base_node_id = branch.root_node.node_id
			else:
				return CommandResult(False, False, "This engine line belongs to a different analysis position.")
			if base_node_id is None:
				return CommandResult(False, False, "This engine line has no saved analysis origin.")
			self._before_branch_change()
			node = self.analysis_modes.analysis_workspace.insert_engine_line(
				branch, viewer, base_node_id=base_node_id, root_fen=viewer.root_fen
			)
			self._on_branch_position_changed(node)
			record = self._node_move(branch, node)
			if record is None:
				return CommandResult(True, True, "Inserted the engine line.")
			return CommandResult(True, True, "Inserted the line:", move=record)
		if name == "analysis_branch":
			self._require_valid_branch_context()
			branch = self.analysis_modes.active_branch
			if branch is None:
				return CommandResult(False, False, "Enter Analyze mode first.")
			children = branch.current_children
			if not children:
				return CommandResult(False, False, "No saved branches at this position.")
			if command.argument is None:
				records: list[MoveRecord] = []
				for node in children:
					record = self._node_move(branch, node)
					if record is not None:
						records.append(record)
				return CommandResult(True, True, self._format_branch_choices(tuple(records)))
			return self._navigate_branch("analysis_branch", command.argument)
		if name in ("analysis_parent", "analysis_root", "analysis_undo", "analysis_redo"):
			self._require_valid_branch_context()
			return self._navigate_branch(name, command.argument)
		if name == "analysis_back":
			self._change_mode(InteractionMode.VIEW)
			return CommandResult(True, True)
		if name in ("analysis_eval", "analysis_best", "analysis_play_best"):
			if self.snapshot().display_position.kind is DisplayKind.ENGINE_PREVIEW:
				# Preview queries belong to the displayed-position engine source, not the
				# persistent branch rooted at the original candidate position.
				return self._as_result(self._fallback(command))
			if self.analysis_modes.mode_state.mode is not InteractionMode.ANALYZE:
				return None
			if self.analysis_modes.active_branch is None:
				return CommandResult(False, False, "Analysis branch is unavailable for this position.")
			self._require_valid_branch_context()
			self.analysis_modes.require_analyze()
			action = {
				"analysis_eval": "evaluation",
				"analysis_best": "best",
				"analysis_play_best": "play_best",
			}[name]
			rank = int(command.argument) if name == "analysis_best" and command.argument else 1
			return self._as_result(self._request_branch_analysis(action, rank))
		if name in ("analysis_prev_line", "analysis_next_line"):
			if self.analysis_modes.engine_line_viewer is not None:
				if self.analysis_modes.mode_state.mode not in {InteractionMode.VIEW, InteractionMode.ANALYZE}:
					return CommandResult(False, False, "Engine lines can be inspected in View or Analyze mode.")
				self.analysis_modes.require_engine_access()
				self._require_valid_engine_line_context()
				viewer = self.analysis_modes.engine_line_viewer
				at_boundary = (
					viewer.current_ply >= len(viewer.selected_line.uci_moves)
					if name == "analysis_next_line"
					else viewer.current_ply <= 0
				)
				if at_boundary:
					message = "End of this engine line." if name == "analysis_next_line" else "At the start of this engine line."
					return self._navigation_outcome(False, False, message, origin=FeedbackOrigin.VARIATION)
				record = (
					self.analysis_modes.next_line_move()
					if name == "analysis_next_line"
					else self.analysis_modes.previous_line_move()
				)
				if record is None:
					message = "End of this engine line." if name == "analysis_next_line" else "At the start of this engine line."
					return self._navigation_outcome(False, False, message, origin=FeedbackOrigin.VARIATION)
				total = len(viewer.selected_line.uci_moves)
				if viewer.current_ply == 0:
					progress = "Starting position of this engine line."
				else:
					progress = f"Position {viewer.current_ply} of {total} in this engine line."
				return self._navigation_outcome(True, True, progress, move=record, origin=FeedbackOrigin.VARIATION)
			if self.analysis_modes.mode_state.mode is InteractionMode.ANALYZE:
				self._require_valid_branch_context()
			return self._as_result(self._cycle_engine_variation(name == "analysis_next_line"))
		if name == "analysis_stop":
			return self._as_result(self._stop_analysis())
		return None

	def _dispatch_hypothetical_move(self, command: BoardCommand) -> CommandResult | None:
		"""Auto-enter Analyze for a typed legal move from View or an active preview."""
		snapshot = self.snapshot()
		mode = self.analysis_modes.mode_state.mode
		viewer = (
			self.analysis_modes.engine_line_viewer
			if snapshot.display_position.kind is DisplayKind.ENGINE_PREVIEW
			else None
		)
		if mode is not InteractionMode.VIEW and viewer is None:
			return None
		if mode not in {InteractionMode.VIEW, InteractionMode.ANALYZE}:
			return None
		if command.argument is None:
			return CommandResult(False, False, "Move notation is required.")
		displayed_position = snapshot.display_position.position
		board = viewer.board if viewer is not None else BoardState(displayed_position.fen).board
		try:
			move = resolve_move_notation(board, command.argument)
			self.analysis_modes.validate_mode(InteractionMode.ANALYZE)
			self.analysis_modes.require_analyze()
		except (PolicyError, ValueError) as error:
			return CommandResult(False, False, str(error))
		if viewer is None and snapshot.display_position.kind is not DisplayKind.SOURCE:
			return CommandResult(False, False, "This displayed position cannot start a hypothetical variation.")
		if viewer is not None and (
			viewer is not self.analysis_modes.engine_line_viewer
			or viewer.board.fen() != displayed_position.fen
		):
			return CommandResult(False, False, "The engine preview changed before the move was applied.")
		if viewer is not None and mode is InteractionMode.VIEW:
			preview_source_position_id = (
				self._engine_position_id_provider()
				if self._engine_position_id_provider is not None
				else snapshot.source_position.cursor_id
			)
			if (
				snapshot.source_position.fen != viewer.root_fen
				or preview_source_position_id != viewer.source_position_id
			):
				return CommandResult(
					False,
					False,
					"The engine preview no longer belongs to the displayed source position.",
				)
		if mode is InteractionMode.VIEW:
			try:
				self._change_mode(InteractionMode.ANALYZE)
			except PolicyError as error:
				return CommandResult(False, False, str(error))
		branch = self.analysis_modes.active_branch
		if branch is None:
			return CommandResult(False, False, "Analysis branch is unavailable for this position.")
		if viewer is None:
			if branch.current_fen != displayed_position.fen:
				return CommandResult(False, False, "The displayed position changed before the move was applied.")
		else:
			self._before_branch_change()
			try:
				branch = self.analysis_modes.continue_preview(viewer)
			except (PolicyError, ValueError) as error:
				return CommandResult(False, False, str(error))
			if branch.current_fen != displayed_position.fen:
				return CommandResult(False, False, "The inspected preview position changed before the move was applied.")
		if viewer is None:
			self._before_branch_change()
		self.analysis_modes.require_analyze()
		node = self.analysis_modes.analysis_workspace.apply_move(branch, move.uci())
		self._on_branch_position_changed(node)
		return CommandResult(True, True, move=self._node_move(branch, node))

	def _change_mode(self, mode: InteractionMode) -> None:
		self.analysis_modes.validate_mode(mode)
		self._before_mode_change(mode)
		self.analysis_modes.set_mode(mode)

	def _require_valid_branch_context(self) -> None:
		if self.analysis_modes.mode_state.mode is not InteractionMode.ANALYZE:
			raise ValueError("Enter Analyze mode first.")
		branch = self.analysis_modes.active_branch
		if branch is None:
			raise ValueError("Analysis branch is unavailable for this position.")
		source = self.snapshot().source_position
		if (
			source.source_id.source_id != branch.source_session_id
			or not self.analysis_modes.owns_branch(branch)
		):
			raise ValueError("The analysis branch no longer matches the source session")

	def _require_valid_engine_line_context(self) -> None:
		viewer = self.analysis_modes.engine_line_viewer
		if viewer is None:
			raise ValueError("No engine line is selected")
		branch = self.analysis_modes.active_branch
		origin_branch = self.analysis_modes.engine_line_origin_branch
		if self.analysis_modes.mode_state.mode is InteractionMode.ANALYZE:
			if origin_branch is not None:
				if origin_branch is not branch or not self.analysis_modes.owns_branch(origin_branch):
					log.debug(
						"Engine line origin mismatch: viewer=%r/%r origin=%r/%r/%r branch=%r/%r/%r/%r",
						viewer.source_position_id,
						viewer.root_fen,
						origin_branch.source_position_id,
						origin_branch.position_id,
						origin_branch.root_fen,
						None if branch is None else branch.source_position_id,
						None if branch is None else branch.position_id,
						None if branch is None else branch.root_fen,
						None if branch is None else branch.current_fen,
					)
					raise ValueError("The engine line no longer matches this analysis branch")
				base_node_id = self.analysis_modes.engine_line_base_node_id
				if base_node_id is None or branch is None:
					raise ValueError("The engine line has no valid analysis origin")
				if branch.node(base_node_id).fen != viewer.root_fen:
					raise ValueError("The engine line no longer matches its analysis origin")
			elif branch is None or viewer.root_fen != branch.root_fen:
				log.debug(
					"Engine line source mismatch: viewer=%r/%r branch=%r/%r/%r/%r origin=None",
					viewer.source_position_id,
					viewer.root_fen,
					None if branch is None else branch.source_position_id,
					None if branch is None else branch.position_id,
					None if branch is None else branch.root_fen,
					None if branch is None else branch.current_fen,
				)
				raise ValueError("The engine line no longer matches this analysis branch")
		else:
			source = self.snapshot().source_position
			position_id = (
				self._engine_position_id_provider()
				if self._engine_position_id_provider is not None
				else source.cursor_id
			)
			viewer.assert_current(position_id)

	def engine_line_context_is_current(self) -> bool:
		"""Return whether the saved engine line still belongs to the displayed source or branch."""
		try:
			self._require_valid_engine_line_context()
		except ValueError:
			return False
		return True

	def _navigate_branch(self, action: str, argument: str | None) -> CommandResult:
		self.analysis_modes.require_analyze()
		self._require_valid_branch_context()
		branch = self.analysis_modes.active_branch
		if branch is None:
			return CommandResult(False, False, "Enter Analyze mode first.")
		previous_node = branch.current_node
		if action == "analysis_branch" or action == "analysis_redo" and argument:
			children = branch.current_children
			index = int(argument or "1") - 1
			if not 0 <= index < len(children):
				raise ValueError(
					f"Branch choice {index + 1} is unavailable. "
					f"{len(children)} branch choice{'s' if len(children) != 1 else ''} available."
				)
			node = self.analysis_modes.analysis_workspace.select_node(branch, children[index].node_id)
		else:
			node = {
				"analysis_parent": lambda: self.analysis_modes.analysis_workspace.parent(branch),
				"analysis_root": lambda: self.analysis_modes.analysis_workspace.root(branch),
				"analysis_undo": lambda: self.analysis_modes.analysis_workspace.undo(branch),
				"analysis_redo": lambda: self.analysis_modes.analysis_workspace.redo(branch),
			}[action]()
		if node is None:
			return self._navigation_outcome(
				False, False, "No branch move is available in that direction.", origin=FeedbackOrigin.HYPOTHETICAL
			)
		if node.node_id == previous_node.node_id:
			return self._navigation_outcome(
				True,
				False,
				"Analysis branch root." if node.parent_node_id is None else None,
				move=self._node_move(branch, node),
				origin=FeedbackOrigin.HYPOTHETICAL,
			)
		self._before_branch_change()
		self.analysis_modes.clear_exploration_lines()
		self._on_branch_position_changed(node)
		stepped_back = action in {"analysis_parent", "analysis_undo"}
		record = None if action == "analysis_root" else self._node_move(branch, previous_node if stepped_back else node)
		message = "Analysis branch root." if record is None and node.parent_node_id is None else None
		return self._navigation_outcome(True, True, message, move=record, origin=FeedbackOrigin.HYPOTHETICAL)

	def _node_move(self, branch: AnalysisBranch, node: AnalysisNode) -> MoveRecord | None:
		"""Describe the move that led to a branch node, from its parent position."""
		if node.parent_node_id is None or node.uci is None:
			return None
		try:
			return describe_uci_line(branch.node(node.parent_node_id).fen, (node.uci,))[0]
		except (ValueError, IndexError):
			return None

	@staticmethod
	def _navigation_outcome(
		accepted: bool,
		changed: bool,
		message: str | None = None,
		*,
		move: MoveRecord | None = None,
		origin: FeedbackOrigin | None = None,
	) -> CommandResult:
		if not accepted:
			effect = NavigationEffect.REJECTED
		elif changed:
			effect = NavigationEffect.CHANGED
		else:
			effect = NavigationEffect.UNCHANGED
		return CommandResult(
			accepted, accepted, message, navigation_effect=effect, move=move, navigation_origin=origin
		)

	@staticmethod
	def _as_result(result: _CommandOutcome) -> CommandResult:
		if isinstance(result, CommandResult):
			return result
		accepted = bool(result)
		return CommandResult(accepted, accepted)

	def _publish(self, event: WorkspaceLifecycleEvent) -> None:
		for listener in tuple(self._listeners):
			listener(event)
