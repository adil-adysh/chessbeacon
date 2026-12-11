from types import SimpleNamespace

from globalPlugins.accessibleLichess.accessible_lichess.application.commands import CommandResult
from globalPlugins.accessibleLichess.accessible_lichess.application.inspection_spec import InspectionReport
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.presentation.speech import (
	FeedbackKind,
	SpeechCoordinator,
	feedback_level,
)
from globalPlugins.accessibleLichess.accessible_lichess.ui.command_result_presenter import (
	present_command_result,
)
from globalPlugins.accessibleLichess.accessible_lichess.ui.control_visibility import set_control_visibility
from globalPlugins.accessibleLichess.accessible_lichess.ui.engine_line_control_view import (
	EngineLineControlView,
)


class _Control:
	def __init__(self, *, shown: bool = True, focused: bool = False):
		self.shown = shown
		self.focused = focused
		self.enabled = True
		self.focus_calls = 0

	def IsShown(self) -> bool:
		return self.shown

	def HasFocus(self) -> bool:
		return self.focused

	def Show(self, show: bool = True) -> bool:
		self.shown = show
		return True

	def SetFocus(self) -> None:
		self.focus_calls += 1
		self.focused = True

	def Enable(self, enable: bool = True) -> bool:
		self.enabled = enable
		return True


def test_visibility_update_is_idempotent_and_preserves_focus_when_already_hidden() -> None:
	control = _Control(shown=False, focused=True)
	fallback = _Control()

	assert set_control_visibility(control, False, fallback) is False
	assert fallback.focus_calls == 0


def test_hiding_a_focused_control_moves_focus_to_the_fallback() -> None:
	control = _Control(shown=True, focused=True)
	fallback = _Control()

	assert set_control_visibility(control, False, fallback) is True
	assert control.shown is False
	assert fallback.focus_calls == 1


def test_engine_line_view_applies_projection_to_shared_buttons() -> None:
	previous = _Control()
	next_button = _Control()
	return_button = _Control()
	fallback = _Control()
	layouts = []
	view = EngineLineControlView(previous, next_button, return_button, fallback, lambda: layouts.append("layout"))
	viewer = SimpleNamespace(current_ply=1, selected_line=SimpleNamespace(uci_moves=("e2e4", "e7e5")))

	view.update(None)
	assert previous.shown is False and next_button.shown is False and return_button.shown is False

	view.update(viewer)
	assert previous.shown is True and next_button.shown is True and return_button.shown is True
	assert previous.enabled is True
	assert next_button.enabled is True
	assert return_button.enabled is True

	view.update(SimpleNamespace(current_ply=2, selected_line=SimpleNamespace(uci_moves=("e2e4", "e7e5"))))
	assert previous.shown is True
	assert next_button.enabled is False

	view.update(SimpleNamespace(current_ply=0, selected_line=SimpleNamespace(uci_moves=("e2e4", "e7e5"))))
	assert previous.shown is False
	assert previous.enabled is False
	assert next_button.enabled is True
	assert return_button.enabled is False


def test_presenter_speaks_formatted_move_and_opens_documents() -> None:
	record = BoardState().push_uci("e2e4")
	messages = []
	documents = []
	reports = []
	present_command_result(
		CommandResult(True, True, "Inserted the line:", move=record),
		messages.append,
		documents.append,
	)
	present_command_result(CommandResult(True, True, document=object()), messages.append, documents.append)
	report = InspectionReport("Rank 4", "Rank 4 details")
	present_command_result(
		CommandResult(True, True, "Rank 4.", report=report),
		messages.append,
		documents.append,
		reports.append,
	)

	assert messages == ["Inserted the line: White pawn e4."]
	assert len(documents) == 1
	assert reports == [report]


def test_repeated_inspection_is_spoken_and_explicit_report_opens_once() -> None:
	speech = SpeechCoordinator()
	messages = []
	documents = []
	reports = []

	def announce(text, *, kind):
		assert kind is FeedbackKind.USER_QUERY
		category, priority = feedback_level(kind)
		speech.announce_text(
			text, messages.append, source="command", category=category, priority=priority, event_id="inspection",
		)

	summary = "White controls 22 squares."
	report = InspectionReport("Control", summary)
	for _ in range(2):
		present_command_result(CommandResult(True, True, summary), announce, documents.append, reports.append)
	present_command_result(
		CommandResult(True, True, summary, report=report), announce, documents.append, reports.append,
	)

	assert messages == [summary, summary]
	assert documents == []
	assert reports == [report]
