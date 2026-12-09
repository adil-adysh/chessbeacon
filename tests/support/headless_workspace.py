from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_modes import (
	AnalysisModeCoordinator,
	ViewSnapshot,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.board_workspace import (
	BoardWorkspaceSession,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import (
	CommandResult,
	parse_board_command,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
	InteractionMode,
	InteractionModeState,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import (
	HistoryNavigator,
	PositionReader,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_coordinator import SoundCoordinator
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_events import SoundEvent
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_preferences import (
	SoundPreferencesStore,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import (
	DisplayKind,
	DisplayPosition,
	PositionRef,
	WorkspaceEvent,
	WorkspaceSnapshot,
)
from globalPlugins.accessibleLichess.accessible_lichess.controller.keyboard import (
	KeyGesture,
	map_board_gesture,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.command_feedback import (
	describe_branch_choices,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.inspection import describe_inspection
from globalPlugins.accessibleLichess.accessible_lichess.presentation.sound_feedback_service import (
	SoundFeedbackService,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.speech import format_line_details


@dataclass
class ManualMonotonic:
	"""Explicit monotonic time for production components that accept a clock callback."""

	current: float = 0.0

	def __call__(self) -> float:
		return self.current

	def advance(self, seconds: float) -> float:
		if seconds < 0:
			raise ValueError("Monotonic time cannot move backwards")
		self.current += seconds
		return self.current


class RecordingSoundSink:
	"""Record effects emitted through the real sound coordinator and feedback service."""

	def __init__(self) -> None:
		self.events: list[tuple[SoundEvent, float]] = []
		self.cancelled_workspaces: set[str] = set()

	def play(self, event: SoundEvent, volume: float) -> None:
		if event.workspace_id not in self.cancelled_workspaces:
			self.events.append((event, volume))

	def cancel_workspace(self, workspace_id: str) -> None:
		self.cancelled_workspaces.add(workspace_id)
		self.events = [item for item in self.events if item[0].workspace_id != workspace_id]


class HeadlessWorkspaceHarness:
	"""Wire production source/workspace/analysis/feedback components without wx or NVDA."""

	def __init__(
		self,
		source: PositionReader,
		*,
		history_navigator: HistoryNavigator | None = None,
		workspace_id: str = "headless-workspace",
		can_analyze: Callable[[], bool] | None = None,
		can_use_engine: Callable[[], bool] | None = None,
		can_play: Callable[[], bool] | None = None,
		initial_square: str = "e4",
		white_at_bottom: bool = True,
	):
		self.source = source
		self.workspace_id = workspace_id
		self.source_session_id = source.source_identity.source_id
		self.monotonic = ManualMonotonic()
		self.workspace_events: list[WorkspaceEvent] = []
		self.engine_requests: list[tuple[str, object]] = []
		self.branch_analysis_requests: list[tuple[str, int]] = []
		self.shown_branches = []
		self.restored_views = []
		self.branch_positions = []
		self.speech_events: list[str] = []
		self.sound_sink = RecordingSoundSink()
		self.sound_preferences = SoundPreferencesStore(
			{
				"enabled": True,
				"volume": 70,
				"theme": "chessbeacon",
				"playHistory": False,
				"playHypothetical": True,
				"playVariations": False,
				"playResults": True,
				"playLowTime": True,
				"customPackPath": "",
			}
		)
		self.sound_feedback = SoundFeedbackService(
			SoundCoordinator(self.sound_sink),
			self.sound_preferences,
		)
		self._closed = False
		mode_state = InteractionModeState()
		can_analyze_callback = can_analyze or (lambda: False)
		can_engine_callback = can_use_engine or (lambda: False)
		can_play_callback = can_play or (lambda: False)

		def source_position() -> PositionRef:
			return source.current_position

		def get_view_snapshot() -> ViewSnapshot:
			position = source_position()
			return ViewSnapshot(
				self.source_session_id,
				position.cursor_id,
				position.fen,
				initial_square,
				white_at_bottom,
			)

		def get_source_position() -> tuple[str, str]:
			position = source_position()
			return position.fen, position.cursor_id

		self.analysis_modes = AnalysisModeCoordinator(
			self.source_session_id,
			mode_state,
			get_source_position=get_source_position,
			get_view_snapshot=get_view_snapshot,
			restore_view=self.restored_views.append,
			show_branch=self.shown_branches.append,
			can_analyze=can_analyze_callback,
			can_use_engine=can_engine_callback,
			can_play=can_play_callback,
			announce_mode=lambda mode: self.speech_events.append(f"mode:{mode.value}"),
			get_source_session_id=lambda: self.source_session_id,
		)

		def snapshot_provider(revision: int) -> WorkspaceSnapshot:
			position = source_position()
			branch = self.analysis_modes.active_branch
			if mode_state.mode is InteractionMode.ANALYZE and branch is not None:
				displayed = PositionRef(
					position.source_id,
					branch.current_node.position_id,
					branch.current_fen,
				)
				kind = DisplayKind.ANALYSIS_BRANCH
			else:
				displayed = position
				kind = DisplayKind.SOURCE
			return WorkspaceSnapshot(
				workspace_id,
				revision,
				position,
				DisplayPosition(displayed, initial_square, white_at_bottom, kind),
				mode_state.mode,
			)

		self.workspace = BoardWorkspaceSession(
			workspace_id,
			self.analysis_modes,
			snapshot_provider=snapshot_provider,
			before_mode_change=lambda _mode: None,
			before_branch_change=lambda: None,
			on_branch_position_changed=self.branch_positions.append,
			start_exploration=lambda action, request: self._record_engine_request(action, request),
			request_branch_analysis=lambda action, rank: self._record_branch_analysis(action, rank),
			cycle_engine_variation=lambda _forward: True,
			stop_analysis=lambda: True,
			format_line_summary=lambda line: str(line),
			format_inspection=describe_inspection,
			format_line_details=format_line_details,
			format_branch_choices=describe_branch_choices,
			fallback=lambda _command: CommandResult(False, False, "Unsupported workspace command"),
			position_reader=source,
			history_navigator=history_navigator,
		)
		self._unsubscribe = self.workspace.subscribe(self.workspace_events.append)

	def _record_engine_request(self, action: str, request: object) -> bool:
		self.engine_requests.append((action, request))
		return True

	def _record_branch_analysis(self, action: str, rank: int) -> bool:
		self.branch_analysis_requests.append((action, rank))
		return True

	def announce(self, text: str) -> None:
		"""Capture text sent by a production presentation callback supplied by a test."""
		self.speech_events.append(text)

	def dispatch_text(self, text: str) -> CommandResult:
		return self.workspace.dispatch(parse_board_command(text))

	def dispatch_gesture(
		self,
		gesture: KeyGesture,
		*,
		board_focused: bool = True,
		command_focused: bool = False,
		spectator_mode: bool = False,
		engine_controls_focused: bool = False,
		line_preview_open: bool = False,
	) -> CommandResult | None:
		action = map_board_gesture(
			gesture,
			board_focused=board_focused,
			command_focused=command_focused,
			spectator_mode=spectator_mode,
			engine_controls_focused=engine_controls_focused,
			line_preview_open=line_preview_open,
		)
		command = action.workspace_command if action is not None else None
		return self.workspace.dispatch(command) if command is not None else None

	def close(self) -> None:
		if self._closed:
			return
		self._closed = True
		self.workspace.close()
		self.sound_feedback.cancel_workspace(self.workspace_id)
		self._unsubscribe()
