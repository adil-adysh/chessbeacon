"""``best N`` searches for enough candidates instead of refusing beyond MultiPV."""

from __future__ import annotations

import sys
from dataclasses import replace
from types import SimpleNamespace

import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisRequestOrigin,
	AnalysisResult,
	AnalysisStatus,
	EngineAnnouncementMode,
	EngineAnnouncementPolicy,
	EngineOptions,
	Variation,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.settings import (
	MAX_CANDIDATE_RANK,
	resolve_candidate_search,
)


def _result(variations: int, *, position_id: str = "p1") -> AnalysisResult:
	lines = tuple(
		Variation(
			rank=rank,
			score_cp=20 * rank,
			mate=None,
			uci_moves=(("g1f3", "d7d5") if rank % 2 else ("e2e4", "e7e5")),
			san_moves=(("Nf3", "d5") if rank % 2 else ("e4", "e5")),
			depth=12,
		)
		for rank in range(1, variations + 1)
	)
	return AnalysisResult(
		fen=chess.STARTING_FEN,
		search_id="s1",
		position_id=position_id,
		depth=12,
		elapsed_ms=40,
		nodes=900,
		variations=lines,
		status=AnalysisStatus.COMPLETE,
	)


def _attach_analysis_orchestrator(dialog, *, started=None):
	"""Keep dialog tests focused on intent; orchestrator behavior has dedicated unit tests."""
	started = started if started is not None else []

	class Orchestrator:
		def __init__(self):
			self._pending_engine_action = None
			self._widened_candidate_rank = None
			self.branch_analysis_auto_enabled = False
			self.active_position_request = None

		@property
		def pending_engine_action(self):
			return self._pending_engine_action

		def set_pending_engine_action(self, action):
			self._pending_engine_action = action

		@property
		def widened_candidate_rank(self):
			return self._widened_candidate_rank

		def set_widened_candidate_rank(self, rank):
			self._widened_candidate_rank = rank

		def set_branch_analysis_auto_enabled(self, enabled):
			self.branch_analysis_auto_enabled = enabled

		def accepts_position_result(self, _result):
			return True

		def request_position_analysis(self, options, *, callback=None, **_kwargs):
			engine = dialog.engine_controller
			return engine.start_analysis(options, callback=callback), True

	dialog.analysis_orchestrator = Orchestrator()
	return started


def test_the_one_off_search_widens_multipv_without_changing_the_saved_value() -> None:
	saved = EngineOptions(multipv=3, time_limit=2.0, pv_length=8)

	widened = resolve_candidate_search(saved, 4)
	assert widened.multipv == 4
	assert (widened.time_limit, widened.pv_length) == (2.0, 8)
	assert saved.multipv == 3, "the saved preference is untouched"

	assert resolve_candidate_search(saved, 2).multipv == 3, "never narrows the search"


@pytest.mark.parametrize("rank", [0, -1, MAX_CANDIDATE_RANK + 1, True, 2.5])
def test_an_impossible_rank_is_rejected(rank) -> None:
	with pytest.raises(ValueError):
		resolve_candidate_search(EngineOptions(), rank)


def _workspace_dialog():
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
		EngineFeedbackPresenter,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import workspace_dialog

	dialog = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dialog._analysis_result = None
	dialog._analysis_branch = None
	dialog._variation_navigator = None
	dialog._position_source = None
	dialog.controller = SimpleNamespace(
		interaction_mode=InteractionMode.VIEW,
		require_capability=lambda _capability: None,
		context="offlineAnalysis",
		policy_service=SimpleNamespace(require=lambda _request: None),
	)
	dialog._position_source = None
	dialog._engine_presenter = EngineFeedbackPresenter()
	dialog._engine_options_from_controls = lambda: EngineOptions(path="engine.exe", multipv=3)
	calls: list[dict] = []
	dialog.engine_controller = SimpleNamespace(
		is_result_current=lambda _result: True,
		auto_analysis_enabled=False,
		start_analysis=lambda options, callback=None: calls.append(
			{"options": options, "callback": callback}
		)
		or "search-1",
	)
	_attach_analysis_orchestrator(dialog)
	dialog.calls = calls
	dialog.spoken = []
	dialog._announce = lambda message, **_kwargs: dialog.spoken.append(message)
	return dialog


def test_workspace_best_4_searches_when_the_current_result_stops_at_three(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _workspace_dialog()
	dialog._analysis_result = _result(3)

	assert dialog._announce_best_move(4) is True

	assert dialog.calls, "a widened search must be started"
	assert dialog.calls[0]["options"].multipv == 4
	assert dialog.analysis_orchestrator.pending_engine_action == "best_move:4"
	assert "Searching this position for choice 4." in dialog.spoken


def test_spectator_escape_restores_the_parent_engine_preview(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	from globalPlugins.accessibleLichess.accessible_lichess.application.engine_line_viewer import (
		EngineLineViewer,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	line = Variation(1, 20, None, ("e2e4", "e7e5"), ("e4", "e5"), 12)
	parent = EngineLineViewer(chess.STARTING_FEN, (line,), "root")
	parent.select_line(1)
	parent.move_forward()
	child = EngineLineViewer(parent.board.fen(), (line,), "root:pv:1:1")
	dialog = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dialog._variation_navigator = parent
	dialog._variation_root_fen = parent.root_fen
	dialog._variation_root_position_id = parent.source_position_id
	dialog._variation_from_branch = False
	dialog._focused_square = "e4"
	dialog._selection_before_variation = "g1"
	dialog._preview_analysis_result = None
	dialog._preview_stack = []
	dialog.analysis_modes = SimpleNamespace(
		engine_line_origin_branch=None,
		engine_line_base_node_id=None,
		set_engine_line_viewer=lambda *_args, **_kwargs: None,
	)
	dialog._render_position = lambda: None
	dialog._sync_variation_analysis_position = lambda **_kwargs: None
	dialog._focus_square = lambda _square: None
	dialog._announce = lambda _message: None
	dialog.engine_results = SimpleNamespace(Set=lambda _items: None)
	dialog._engine_presenter = SimpleNamespace(variation=lambda *_args: "line")
	dialog._push_current_preview(child.root_fen)
	dialog._variation_navigator = child
	dialog._variation_root_fen = child.root_fen
	dialog._variation_root_position_id = child.source_position_id

	assert dialog._return_from_line_preview() is True
	assert dialog._variation_navigator is parent
	assert dialog._variation_root_position_id == "root"
	assert dialog._focused_square == "e4"
	assert dialog._preview_stack == []


def test_workspace_best_4_announces_the_fourth_choice_when_it_arrives(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _workspace_dialog()
	dialog._analysis_result = _result(4)

	assert dialog._announce_best_move(4) is True
	assert dialog.calls == [], "no extra search when the line is already there"
	assert dialog.spoken[0].startswith("Choice number 4:")


def test_workspace_stops_after_one_widened_search(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _workspace_dialog()
	dialog._analysis_result = _result(3)

	dialog._announce_best_move(4)
	spoken_before = len(dialog.spoken)
	# The engine answered with three lines anyway (the position has that few moves).
	assert dialog._announce_best_move(4) is False
	assert len(dialog.calls) == 1, "one retry only, never a search loop"
	assert "Only 3 candidate moves are available" in dialog.spoken[spoken_before]


def test_workspace_best_4_searches_when_nothing_has_been_analysed(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _workspace_dialog()
	dialog._analysis_result = None

	assert dialog._announce_best_move(4) is True

	assert dialog.calls[0]["options"].multipv == 4
	assert dialog.analysis_orchestrator.pending_engine_action == "best_move:4"
	assert "Searching this position for choice 4." in dialog.spoken


@pytest.mark.parametrize("kind", ["workspace", "watch"])
def test_g_announces_only_the_best_move_while_ranked_best_includes_evaluation(monkeypatch, kind) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import BoardCommand

	dialog = _line_dialog(kind)
	assert dialog._execute_source_semantic_action(BoardCommand("analysis_best")) is True
	assert dialog.spoken == [dialog._engine_presenter.best_move_only(_result(3).variations[0], chess.STARTING_FEN)]

	dialog.spoken.clear()
	assert dialog._execute_source_semantic_action(BoardCommand("analysis_best", "2")) is True
	assert dialog.spoken == [dialog._engine_presenter.candidate_summary(_result(3).variations[1], chess.STARTING_FEN)]


def test_workspace_evaluation_request_starts_analysis_without_automatic_mode(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _workspace_dialog()

	assert dialog._announce_current_evaluation() is True

	assert dialog.calls and dialog.calls[0]["options"].multipv == 3
	assert dialog.analysis_orchestrator.pending_engine_action == "evaluation"
	assert "Analyzing this position for an evaluation." in dialog.spoken


@pytest.mark.parametrize("kind", ["workspace", "watch"])
def test_entering_analyze_mode_preserves_compatible_source_calculation(monkeypatch, kind) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs, workspace_dialog

	if kind == "workspace":
		dialog = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	else:
		dialog = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	stopped = []
	dialog.engine_controller = SimpleNamespace(stop_analysis=lambda *args: stopped.append(args))
	dialog.engine_exploration = SimpleNamespace(cancel=lambda *args, **kwargs: stopped.append((args, kwargs)))
	dialog._before_workspace_mode_change(InteractionMode.ANALYZE)

	assert stopped == []


def test_workspace_evaluation_uses_the_inspected_preview_target(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
	)

	dialog = _workspace_dialog()
	preview_fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
	dialog._variation_navigator = SimpleNamespace(current_ply=3)
	dialog._analysis_result = _result(3)
	dialog._preview_analysis_result = replace(
		_result(2, position_id="preview:line:1:ply:3"), fen=preview_fen,
	)
	dialog.controller.interaction_mode = InteractionMode.VIEW
	dialog.engine_controller.is_result_current = lambda _result: True
	expected = dialog._engine_presenter.evaluation(
		dialog._preview_analysis_result.variations[0], explicit=True,
	)

	assert dialog._announce_current_evaluation() is True

	assert dialog.spoken[-1] == expected
	assert dialog.calls == [], "the current preview result is reused directly"


def test_the_watch_window_also_widens_the_search(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
		InteractionModeState,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
		EngineFeedbackPresenter,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	dialog = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dialog._analysis_result = _result(3)
	dialog._analysis_branch = None
	dialog._analysis_mode_state = InteractionModeState(InteractionMode.VIEW)
	dialog._engine_presenter = EngineFeedbackPresenter()
	dialog._engine_settings = SimpleNamespace(
		current=lambda: SimpleNamespace(announcements=EngineAnnouncementPolicy())
	)
	dialog._current_engine_options = lambda: EngineOptions(path="engine.exe", multipv=3)
	calls: list[dict] = []
	dialog.engine_controller = SimpleNamespace(
		is_result_current=lambda _result: True,
		auto_analysis_enabled=False,
		start_analysis=lambda options, callback=None: calls.append({"options": options}) or "search-1",
	)
	_attach_analysis_orchestrator(dialog)
	dialog.spoken = []
	dialog._announce = lambda message, **_kwargs: dialog.spoken.append(message)

	assert dialog._announce_best_move(4) is True
	assert calls[0]["options"].multipv == 4
	assert dialog.analysis_orchestrator.pending_engine_action == "best_move:4"
	assert "Searching this position for choice 4." in dialog.spoken


def test_watch_evaluation_request_starts_analysis_without_automatic_mode(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _line_dialog("watch")
	dialog._analysis_result = None

	assert dialog._announce_evaluation() is True

	assert dialog.coordination["started"] == [dialog._current_engine_options()]
	assert dialog.analysis_orchestrator.pending_engine_action == "evaluation"
	assert "Analyzing this position for an evaluation." in dialog.spoken


def _line_dialog(kind: str):
	"""A dialog stub whose analysis result is the only source of engine lines."""
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import CommandResult
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
		InteractionModeState,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
		EngineFeedbackPresenter,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs, workspace_dialog

	coordination: dict[str, object] = {"viewer": None, "dispatched": [], "started": []}

	def set_viewer(viewer, **_kwargs):
		coordination["viewer"] = viewer

	def dispatch(command):
		coordination["dispatched"].append((command.name, command.argument))
		return CommandResult(True, True, "Choice number 2: White pawn to e4.")

	class Modes:
		engine_line_viewer = None

		def set_engine_line_viewer(self, viewer, **_kwargs):
			self.engine_line_viewer = viewer
			coordination["viewer"] = viewer

		def clear_exploration_lines(self):
			self.engine_line_viewer = None

		def next_line_move(self):
			if self.engine_line_viewer is None:
				return None
			return self.engine_line_viewer.move_forward()

	if kind == "workspace":
		dialog = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
		dialog._analysis_branch = None
		dialog._variation_navigator = None
		dialog._position_source = None
		dialog.controller = SimpleNamespace(
			interaction_mode=InteractionMode.VIEW,
			require_capability=lambda _capability: None,
			context="offlineAnalysis",
			engine_position_snapshot=lambda: (chess.STARTING_FEN, "p1"),
			policy_service=SimpleNamespace(require=lambda _request: None),
		)
		dialog._engine_options_from_controls = lambda: EngineOptions(path="engine.exe", multipv=3)
	else:
		dialog = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
		dialog._analysis_branch = None
		dialog._variation_navigator = None
		dialog._mode_source_position = lambda: (chess.STARTING_FEN, "p1")
		dialog._analysis_mode_state = InteractionModeState(InteractionMode.VIEW)
		dialog._current_engine_options = lambda: EngineOptions(path="engine.exe", multipv=3)
		dialog.cursor = SimpleNamespace(position_available=True)
	dialog._analysis_result = _result(3)
	dialog.analysis_modes = Modes()
	dialog.workspace_session = SimpleNamespace(dispatch=dispatch)
	dialog.workspace_session.engine_line_context_is_current = lambda: True
	dialog.engine_controller = SimpleNamespace(
		is_result_current=lambda _result: True,
		auto_analysis_enabled=False,
		start_analysis=lambda options, callback=None: coordination["started"].append(options) or "search-1",
	)
	_attach_analysis_orchestrator(dialog, started=coordination["started"])
	dialog._engine_presenter = EngineFeedbackPresenter()
	dialog._show_engine_line = lambda _viewer: None
	dialog._speech_session_id = f"test-{kind}"
	dialog._sound_feedback = None
	dialog.spoken = []
	dialog._announce = lambda message, **_kwargs: dialog.spoken.append(message)
	dialog.coordination = coordination
	return dialog


def test_watch_candidate_search_before_a_position_exists_answers_without_an_engine_error(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _line_dialog("watch")
	dialog.cursor = SimpleNamespace(position_available=False)
	dialog.analysis_orchestrator.set_pending_engine_action("best_move:2")

	assert dialog._request_candidate_search(2) is False

	assert dialog.coordination["started"] == [], "no engine search without a board position"
	assert dialog.analysis_orchestrator.pending_engine_action is None
	assert dialog.spoken[-1] == (
		"No confirmed game position is available yet. Wait for the game to load, then try again."
	)


def test_watch_evaluation_before_a_position_exists_does_not_start_the_engine(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _line_dialog("watch")
	dialog.cursor = SimpleNamespace(position_available=False)
	dialog.analysis_orchestrator.set_pending_engine_action("evaluation")

	assert dialog._request_evaluation_search() is False

	assert dialog.coordination["started"] == []
	assert dialog.analysis_orchestrator.pending_engine_action is None
	assert "No confirmed game position is available yet" in dialog.spoken[-1]


@pytest.mark.parametrize("kind", ["workspace", "watch"])
def test_stale_preview_from_an_old_context_is_discarded_before_opening_candidate(monkeypatch, kind) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.engine_line_viewer import (
		EngineLineViewer,
	)

	dialog = _line_dialog(kind)
	stale = EngineLineViewer(chess.STARTING_FEN, _result(3).variations, "old-branch-position")
	dialog.analysis_modes.engine_line_viewer = stale
	dialog.workspace_session.engine_line_context_is_current = lambda: False
	dialog._analysis_result = replace(_result(3), position_id="current-source-position")
	dialog.engine_controller.is_result_current = lambda result: True
	if kind == "workspace":
		dialog.controller.engine_position_snapshot = lambda: (chess.STARTING_FEN, "current-source-position")
	else:
		dialog._mode_source_position = lambda: (chess.STARTING_FEN, "current-source-position")

	assert dialog._ensure_engine_line_viewer()
	assert dialog.analysis_modes.engine_line_viewer is not stale
	assert dialog.analysis_modes.engine_line_viewer.source_position_id == "current-source-position"


@pytest.mark.parametrize("kind", ["workspace", "watch"])
@pytest.mark.parametrize("action", ["evaluation", "best_move_only:1", "best_move:2"])
@pytest.mark.parametrize(("changed", "expected_count"), [(False, 2), (True, 2)])
def test_explicit_evaluation_announces_first_interim_and_only_a_changed_final(
	kind, action, changed, expected_count, monkeypatch,
) -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
		EngineAnnouncementMode,
		EngineAnnouncementPolicy,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_announcements import (
		EngineAnnouncementPlanner,
		ExplicitQueryAnnouncementTracker,
	)

	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _line_dialog(kind)
	dialog._explicit_query_announcements = ExplicitQueryAnnouncementTracker()
	dialog._engine_announcements = EngineAnnouncementPlanner(
		EngineAnnouncementPolicy(EngineAnnouncementMode.OFF)
	)
	settings = SimpleNamespace(current=lambda: SimpleNamespace(announcements=EngineAnnouncementPolicy(EngineAnnouncementMode.OFF)))
	if kind == "workspace":
		dialog.engine_settings = settings
		dialog._engine_shutdown = False
		from globalPlugins.accessibleLichess.accessible_lichess.ui import workspace_dialog
		on_result = workspace_dialog.ChessDialog._on_engine_result
		status_name = "engine_status"
	else:
		dialog._engine_settings = settings
		dialog._closing = False
		from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs
		on_result = spectator_dialogs.WatchGameDialog._on_engine_result
		status_name = "analysis_status"

	class Label:
		def SetLabel(self, _value):
			pass

	class ResultList:
		def __init__(self):
			self.items: list[str] = []

		def GetSelection(self):
			return -1

		def Set(self, items):
			self.items = list(items)

		def GetCount(self):
			return len(self.items)

		def SetSelection(self, _selection):
			pass

	setattr(dialog, status_name, Label())
	dialog.engine_results = ResultList()
	dialog._update_engine_analysis_controls = lambda: None
	dialog._analysis_result = None
	dialog.analysis_orchestrator.set_pending_engine_action(action)
	interim = replace(_result(3), status=AnalysisStatus.PROVISIONAL)
	rank = int(action.split(":", 1)[1]) if ":" in action else 1
	base_score = interim.variations[rank - 1].score_cp
	final_score = base_score + (60 if changed else 0)
	updated_line = replace(interim.variations[rank - 1], score_cp=final_score)
	if changed and action.startswith("best_move_only:"):
		updated_line = replace(updated_line, uci_moves=("d2d4", "d7d5"), san_moves=("d4", "d5"))
	final_variations = list(interim.variations)
	final_variations[rank - 1] = updated_line
	final = replace(
		interim,
		status=AnalysisStatus.COMPLETE,
		variations=tuple(final_variations),
	)

	on_result(dialog, interim)
	on_result(dialog, interim)
	assert dialog.analysis_orchestrator.pending_engine_action == action
	assert len(dialog.spoken) == 1
	assert dialog.spoken[0].startswith("Preliminary.")

	on_result(dialog, final)

	assert dialog.analysis_orchestrator.pending_engine_action is None
	assert len(dialog.spoken) == expected_count
	if expected_count == 2:
		assert not dialog.spoken[-1].startswith("Preliminary.")
		if not changed:
			assert "confirms the preliminary" in dialog.spoken[-1]


@pytest.mark.parametrize("kind", ["workspace", "watch"])
def test_explicit_queries_prefer_the_active_interim_over_an_older_completed_result(kind) -> None:
	dialog = _line_dialog(kind)
	completed = _result(3)
	interim = replace(completed, search_id="search-2", status=AnalysisStatus.PROVISIONAL)
	dialog._analysis_result = completed
	dialog._preliminary_analysis_result = interim
	if kind == "workspace":
		result = dialog._current_engine_result(pending_action="evaluation")
	else:
		result = dialog._current_result(pending_action="evaluation")

	assert result is interim


def test_watch_evaluation_uses_the_currently_inspected_engine_preview(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _line_dialog("watch")
	preview_result = replace(_result(3), position_id="preview-position")
	dialog._variation_navigator = object()
	dialog._preview_analysis_result = preview_result
	dialog._analysis_result = _result(3)
	dialog.engine_controller.is_result_current = lambda result: result is preview_result

	assert dialog._announce_evaluation() is True
	assert dialog.coordination["started"] == []
	assert dialog.spoken == [
		dialog._engine_presenter.evaluation(preview_result.variations[0], explicit=True)
	]


@pytest.mark.parametrize("kind", ["workspace", "watch"])
def test_alt_number_opens_a_line_from_the_current_result(monkeypatch, kind) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import BoardCommand

	dialog = _line_dialog(kind)
	assert dialog.analysis_modes.engine_line_viewer is None

	assert dialog._run_workspace_command(BoardCommand("analysis_select_line", "2")) is True

	viewer = dialog.coordination["viewer"]
	assert viewer is not None, "the current result became a selectable line list"
	assert len(viewer.lines) == 3
	assert dialog.coordination["dispatched"] == [("analysis_select_line", "2")]
	assert viewer.current_ply == 1
	assert dialog.coordination["started"] == [], "no search was needed"


@pytest.mark.parametrize("kind", ["workspace", "watch"])
def test_shift_g_forwards_the_fresh_preview_move_to_shared_workspace(monkeypatch, kind) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import CommandResult
	from globalPlugins.accessibleLichess.accessible_lichess.application.engine_line_viewer import (
		EngineLineViewer,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState

	dialog = _line_dialog(kind)
	viewer = EngineLineViewer(chess.STARTING_FEN, _result(3).variations, "p1")
	viewer.select_line(1)
	viewer.move_forward()
	result = replace(_result(3), fen=viewer.board.fen())
	dialog.analysis_modes.require_engine_access = lambda: None
	commands = []
	dialog.workspace_session.dispatch = lambda command: (
		commands.append((command.name, command.argument))
		or CommandResult(True, True, move=BoardState().push_uci("g1f3"))
	)

	assert dialog._continue_preview_with_best_move(result, viewer)
	assert commands == [("move", "g1f3")]
	assert any("White knight f3" in message for message in dialog.spoken)


@pytest.mark.parametrize("kind", ["workspace", "watch"])
@pytest.mark.parametrize("dispatch_name", ["_run_workspace_command", "_dispatch_workspace_command"])
def test_candidate_comparison_routes_through_preview_activation_even_with_viewer(
	monkeypatch, kind, dispatch_name
) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import BoardCommand

	dialog = _line_dialog(kind)
	dialog.analysis_modes.engine_line_viewer = object()
	calls = []
	dialog._open_engine_line_rank = lambda rank: calls.append(rank) or True

	assert getattr(dialog, dispatch_name)(BoardCommand("analysis_select_line", "2")) is True
	assert calls == ["2"]
	assert dialog.coordination["dispatched"] == []


@pytest.mark.parametrize("kind", ["workspace", "watch"])
def test_z_keeps_branch_analysis_enabled_when_the_current_result_is_already_cached(monkeypatch, kind) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
	)

	dialog = _line_dialog(kind)
	dialog._analysis_branch = object()
	dialog.analysis_orchestrator.active_search_id = None
	dialog._guard_analysis_mode = lambda: True
	dialog._analyze_branch_position = lambda *_args, **_kwargs: True
	dialog.engine_exploration = SimpleNamespace(has_active_job=False)
	dialog._update_engine_analysis_controls = lambda: None
	if kind == "workspace":
		dialog.controller.interaction_mode = InteractionMode.ANALYZE
		dialog.engine_service = SimpleNamespace(get_analysis_status=lambda: AnalysisStatus.COMPLETE)
		dialog._toggle_engine_analysis()
	else:
		dialog._analysis_mode_state = SimpleNamespace(mode=InteractionMode.ANALYZE)
		dialog._engine_service = SimpleNamespace(get_analysis_status=lambda: AnalysisStatus.COMPLETE)
		dialog._toggle_analysis()

	assert dialog.analysis_orchestrator.branch_analysis_auto_enabled is True
	assert "Automatic analysis enabled for the current analysis branch." in dialog.spoken


@pytest.mark.parametrize("kind", ["workspace", "watch"])
def test_alt_number_reuses_an_accepted_branch_result(monkeypatch, kind) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.engine.branch import AnalysisBranch
	from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import GameContext

	dialog = _line_dialog(kind)
	branch = AnalysisBranch("source-1", "source-position-1", chess.STARTING_FEN)
	result = replace(_result(3), position_id=branch.position_id)
	branch.associate_engine_result(result)
	dialog._analysis_branch = branch
	dialog._analysis_result = result
	if kind == "workspace":
		dialog.controller.interaction_mode = InteractionMode.ANALYZE
		dialog.controller.context = GameContext.OFFLINE_ANALYSIS
		dialog.controller.policy_service = SimpleNamespace(
			engine_authorization_revision=lambda _context: 7,
		)
	else:
		dialog._analysis_mode_state = SimpleNamespace(mode=InteractionMode.ANALYZE)
		dialog.analysis_source = SimpleNamespace(context=GameContext.OFFLINE_ANALYSIS)
		dialog._account_guard = SimpleNamespace(policy_service=SimpleNamespace(
			engine_authorization_revision=lambda _context: 7,
		))
	dialog.analysis_orchestrator = SimpleNamespace(
		is_branch_result_current=lambda candidate, **_kwargs: candidate is result,
	)
	dialog.engine_controller.is_result_current = lambda _candidate: False

	assert dialog._ensure_engine_line_viewer()
	assert dialog.coordination["viewer"] is not None
	assert len(dialog.coordination["viewer"].lines) == 3
	assert dialog.coordination["started"] == []


@pytest.mark.parametrize("kind", ["workspace", "watch"])
def test_alt_number_searches_when_there_is_no_result_yet(monkeypatch, kind) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import BoardCommand

	dialog = _line_dialog(kind)
	dialog._analysis_result = None

	assert dialog._run_workspace_command(BoardCommand("analysis_select_line", "5")) is True

	started = dialog.coordination["started"]
	assert started and started[0].multipv == 5
	assert dialog.analysis_orchestrator.pending_engine_action == "select_line:5"
	assert "Searching this position for 5 candidate lines." in dialog.spoken
	assert dialog.coordination["dispatched"] == []


@pytest.mark.parametrize("kind", ["workspace", "watch"])
def test_alt_number_in_analyze_searches_the_branch_instead_of_the_source(monkeypatch, kind) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import BoardCommand
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
	)

	dialog = _line_dialog(kind)
	dialog._analysis_branch = object()
	dialog._analysis_result = None
	dialog._ensure_engine_line_viewer = lambda: False
	branch_requests = []
	source_requests = []
	dialog._analyze_branch_position = lambda action, rank, **kwargs: branch_requests.append(
		(action, rank, kwargs.get("request_origin"))
	) or True
	dialog._request_candidate_search = lambda rank, **_kwargs: source_requests.append(rank) or True
	if kind == "workspace":
		dialog.controller.interaction_mode = InteractionMode.ANALYZE
	else:
		dialog._analysis_mode_state = SimpleNamespace(mode=InteractionMode.ANALYZE)

	assert dialog._run_workspace_command(BoardCommand("analysis_select_line", "4")) is True
	assert branch_requests and branch_requests[0][0:2] == ("select_line", 4)
	assert source_requests == []


@pytest.mark.parametrize("kind", ["workspace", "watch"])
def test_alt_number_widens_when_the_current_result_has_too_few_ranks(monkeypatch, kind) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
	)

	dialog = _line_dialog(kind)
	dialog.analysis_modes = SimpleNamespace(engine_line_viewer=None)
	dialog._ensure_engine_line_viewer = lambda: True
	dialog.analysis_modes.engine_line_viewer = SimpleNamespace(lines=_result(3).variations)
	requests = []
	dialog._request_candidate_search = lambda rank, **kwargs: requests.append((rank, kwargs)) or True
	if kind == "workspace":
		dialog.controller.interaction_mode = InteractionMode.VIEW
	else:
		dialog._analysis_mode_state = SimpleNamespace(mode=InteractionMode.VIEW)

	assert dialog._open_engine_line_rank("5") is True
	assert requests == [(5, {"action": "select_line"})]


def test_a_branch_evaluation_is_never_widened_from_the_source(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
		InteractionModeState,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
		EngineFeedbackPresenter,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	branch_result = _result(3)
	dialog = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dialog._analysis_result = branch_result
	dialog._analysis_mode_state = InteractionModeState(InteractionMode.ANALYZE)
	dialog._analysis_branch = SimpleNamespace(
		current_node=SimpleNamespace(evaluation=branch_result),
	)
	dialog.analysis_modes = SimpleNamespace(require_engine_access=lambda: None)
	dialog._engine_presenter = EngineFeedbackPresenter()
	dialog._current_engine_options = lambda: EngineOptions(path="engine.exe", multipv=3)
	calls: list[object] = []
	dialog.engine_controller = SimpleNamespace(
		is_result_current=lambda _result: True,
		auto_analysis_enabled=False,
		start_analysis=lambda options, callback=None: calls.append(options) or "search-1",
	)
	_attach_analysis_orchestrator(dialog)
	dialog.spoken = []
	dialog._announce = lambda message, **_kwargs: dialog.spoken.append(message)

	assert dialog._announce_best_move(4) is False

	assert calls == [], "the source position must not be searched for a branch request"
	assert "Only 3 candidate moves are available" in dialog.spoken[-1]


def test_the_watch_window_opens_the_line_when_the_searched_result_arrives(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _line_dialog("watch")
	dialog._closing = False
	dialog.analysis_orchestrator.set_pending_engine_action("select_line:2")
	dialog._update_engine_analysis_controls = lambda: None
	dialog.analysis_status = SimpleNamespace(SetLabel=lambda _text: None)
	dialog.engine_results = SimpleNamespace(Set=lambda _items: None)
	dialog._engine_settings = SimpleNamespace(
		current=lambda: SimpleNamespace(announcements=EngineAnnouncementPolicy())
	)

	dialog._on_engine_result(_result(3))

	assert dialog.coordination["viewer"] is not None
	assert dialog.coordination["dispatched"] == [("analysis_select_line", "2")]
	assert dialog.coordination["viewer"].current_ply == 1


def test_shift_g_in_view_enters_analysis_only_after_a_complete_result(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import (
		BoardCommand,
		CommandResult,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
	from globalPlugins.accessibleLichess.accessible_lichess.engine.branch import AnalysisBranch

	dialog = _line_dialog("workspace")
	dialog.controller.board = BoardState(chess.STARTING_FEN)
	dialog.controller.mode = SimpleNamespace(value="pgn_review")
	dialog.controller.require_capability = lambda _capability: None
	dialog.analysis_modes.validate_mode = lambda mode: None
	dialog.analysis_modes.require_engine_access = lambda: None
	dialog._variation_navigator = None
	dialog._analysis_branch = None
	dialog._guard_hypothetical_mode = lambda: True
	result = _result(3)
	dialog._current_engine_result = lambda **_kwargs: result
	commands = []

	def dispatch(command):
		commands.append(command)
		if command.name == "mode_analyze":
			dialog.controller.interaction_mode = InteractionMode.ANALYZE
			dialog._analysis_branch = AnalysisBranch("test-workspace", "source-position", result.fen)
		return CommandResult(True, True)

	dialog.workspace_session.dispatch = dispatch
	dialog._run_workspace_command = lambda command: commands.append(command) or True

	dialog._play_best_move()

	assert commands[0].name == "mode_analyze"
	assert commands[1] == BoardCommand("move", result.variations[0].uci_moves[0])
	assert dialog.controller.interaction_mode is InteractionMode.ANALYZE


def test_shift_g_in_view_does_not_create_a_branch_without_a_completed_result(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState

	dialog = _line_dialog("workspace")
	dialog.controller.board = BoardState(chess.STARTING_FEN)
	dialog.controller.mode = SimpleNamespace(value="pgn_review")
	dialog.controller.require_capability = lambda _capability: None
	dialog.analysis_modes.validate_mode = lambda _mode: None
	dialog.analysis_modes.require_engine_access = lambda: None
	dialog._variation_navigator = None
	dialog._current_engine_result = lambda **_kwargs: None
	dialog.workspace_session.dispatch = lambda _command: pytest.fail("must not create an empty branch")

	dialog._play_best_move()


def test_the_watch_window_stops_after_one_widened_search(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
		InteractionModeState,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
		EngineFeedbackPresenter,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	dialog = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dialog._analysis_result = _result(3)
	dialog._analysis_branch = None
	dialog._analysis_mode_state = InteractionModeState(InteractionMode.VIEW)
	dialog._engine_presenter = EngineFeedbackPresenter()
	dialog._current_engine_options = lambda: EngineOptions(path="engine.exe", multipv=3)
	calls: list[dict] = []
	dialog.engine_controller = SimpleNamespace(
		is_result_current=lambda _result: True,
		auto_analysis_enabled=False,
		start_analysis=lambda options, callback=None: calls.append({"options": options}) or "search-1",
	)
	_attach_analysis_orchestrator(dialog)
	dialog.spoken = []
	dialog._announce = lambda message, **_kwargs: dialog.spoken.append(message)

	dialog._announce_best_move(4)
	spoken_before = len(dialog.spoken)
	assert dialog._announce_best_move(4) is False
	assert len(calls) == 1, "one retry only, never a search loop"
	assert "Only 3 candidate moves are available" in dialog.spoken[spoken_before]


def _branch_analysis_dialog(kind: str, result: AnalysisResult, policy: EngineAnnouncementPolicy):
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_announcements import (
		EngineAnnouncementPlanner,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
		EngineFeedbackPresenter,
	)
	if kind == "workspace":
		from globalPlugins.accessibleLichess.accessible_lichess.ui import workspace_dialog
		dialog = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
		dialog._engine_options_from_controls = lambda: EngineOptions(path="engine.exe", multipv=3)
		dialog.engine_settings = SimpleNamespace(current=lambda: SimpleNamespace(announcements=policy))
		context = SimpleNamespace(context="offlineAnalysis")
		context.policy_service = SimpleNamespace(engine_authorization_revision=lambda _context: 0)
		dialog.controller = context
		analysis_method = workspace_dialog.ChessDialog._analyze_branch_position
	else:
		from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs
		dialog = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
		dialog._closing = False
		dialog._current_engine_options = lambda: EngineOptions(path="engine.exe", multipv=3)
		dialog._engine_settings = SimpleNamespace(current=lambda: SimpleNamespace(announcements=policy))
		dialog.analysis_source = SimpleNamespace(context="publicSpectator")
		dialog._account_guard = SimpleNamespace(
			policy_service=SimpleNamespace(engine_authorization_revision=lambda _context: 0)
		)
		analysis_method = spectator_dialogs.WatchGameDialog._analyze_branch_position

	branch = SimpleNamespace(
		position_id="p1",
		source_position_id="source-position",
		current_fen=chess.STARTING_FEN,
		source_session_id="source",
		revision=1,
		current_node_id="root",
		current_node=SimpleNamespace(evaluation=result),
	)
	dialog._analysis_branch = branch
	dialog._engine_shutdown = False
	dialog._guard_analysis_mode = lambda: True
	dialog._can_edit_hypothetical = lambda: True
	dialog._engine_presenter = EngineFeedbackPresenter()
	dialog._engine_announcements = EngineAnnouncementPlanner(policy)
	dialog._branch_result_options = {(id(branch), "p1"): EngineOptions(path="engine.exe", multipv=3)}
	dialog.spoken = []
	dialog._announce = lambda message, **_kwargs: dialog.spoken.append(message)
	dialog.engine_exploration = SimpleNamespace(cancel=lambda **_kwargs: None)
	dialog.engine_controller = SimpleNamespace(stop_analysis=lambda *_args: None)
	dialog.analysis_orchestrator = SimpleNamespace(
		is_branch_result_current=lambda *_args, **_kwargs: True,
		start_branch_analysis=lambda *args, **kwargs: setattr(dialog, "started_request", (args, kwargs)),
	)
	dialog._analysis_method = analysis_method
	return dialog


@pytest.mark.parametrize("kind", ["workspace", "spectator"])
def test_shift_g_with_cached_branch_result_announces_the_applied_move(kind, monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import CommandResult
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.command_feedback import (
		format_command_result,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.move_speech import Verbosity

	policy = EngineAnnouncementPolicy(EngineAnnouncementMode.OFF)
	dialog = _branch_analysis_dialog(kind, _result(3), policy)
	move = BoardState().push_uci("g1f3")
	dialog.workspace_session = SimpleNamespace(
		dispatch=lambda _command: CommandResult(True, True, move=move)
	)
	dialog._begin_explicit_query = lambda *_args: None
	dialog._present_command_result = lambda result: dialog._announce(
		format_command_result(result, Verbosity.BEGINNER) or ""
	)
	dialog._speech_session_id = "analysis-test"
	dialog._sound_feedback = object()
	sound_events = []
	module_name = "workspace_dialog" if kind == "workspace" else "spectator_dialogs"
	module = sys.modules[f"globalPlugins.accessibleLichess.accessible_lichess.ui.{module_name}"]
	monkeypatch.setattr(
		module,
		"present_hypothetical_move_sound",
		lambda *_args, **kwargs: sound_events.append(kwargs),
	)

	assert dialog._analysis_method(dialog, "play_best") is True
	assert dialog.spoken == ["White knight from g1 to f3."]
	assert sound_events[0]["event_id"] == f"branch:{dialog._analysis_branch.source_position_id}:{dialog._analysis_branch.current_node_id}"


@pytest.mark.parametrize("kind", ["workspace", "spectator"])
def test_automatic_branch_result_respects_saved_announcement_off(kind, monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	policy = EngineAnnouncementPolicy(EngineAnnouncementMode.OFF)
	dialog = _branch_analysis_dialog(kind, _result(3), policy)

	assert dialog._analysis_method(
		dialog, "evaluation", request_origin=AnalysisRequestOrigin.AUTOMATIC,
	) is True
	assert dialog.spoken == []


@pytest.mark.parametrize("kind", ["workspace", "spectator"])
def test_explicit_branch_evaluation_answers_when_automatic_speech_is_off(kind, monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	policy = EngineAnnouncementPolicy(EngineAnnouncementMode.OFF)
	dialog = _branch_analysis_dialog(kind, _result(3), policy)

	assert dialog._analysis_method(dialog, "evaluation") is True
	assert dialog.spoken
	assert "Analysis complete." not in dialog.spoken[0]


@pytest.mark.parametrize("kind", ["workspace", "spectator"])
def test_automatic_branch_does_not_treat_a_preliminary_result_as_complete(kind, monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	policy = EngineAnnouncementPolicy(EngineAnnouncementMode.OFF)
	dialog = _branch_analysis_dialog(kind, replace(_result(3), status=AnalysisStatus.PROVISIONAL), policy)

	assert dialog._analysis_method(
		dialog, "evaluation", request_origin=AnalysisRequestOrigin.AUTOMATIC,
	) is True
	assert hasattr(dialog, "started_request"), "automatic work must join/refine instead of ending on a preview"
	assert dialog.started_request[1]["request_origin"] is AnalysisRequestOrigin.AUTOMATIC

