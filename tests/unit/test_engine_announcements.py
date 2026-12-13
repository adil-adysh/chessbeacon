"""Automatic engine speech: the saved policy decides whether, when and how much."""

from __future__ import annotations

from dataclasses import replace

import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.engine.configuration import (
	serialize_engine_options,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisRequestOrigin,
	AnalysisResult,
	AnalysisStatus,
	EngineAnnouncementMode,
	EngineAnnouncementPolicy,
	EngineAnnouncementTrigger,
	EngineOptions,
	ExplorationBudgets,
	Variation,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.settings import EngineSettingsStore
from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_announcements import (
	ANNOUNCEMENT_MODE_LABELS,
	ANNOUNCEMENT_TRIGGER_LABELS,
	EngineAnnouncementPlanner,
	ExplicitQueryAnnouncementTracker,
	announcement_mode_from_label,
	announcement_trigger_from_label,
	describe_announcement_policy,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
	EngineFeedbackPresenter,
)


def _result(*, position_id: str = "p1", variations: int = 1, status: AnalysisStatus = AnalysisStatus.COMPLETE) -> AnalysisResult:
	lines = tuple(
		Variation(
			rank=rank,
			score_cp=30 * rank,
			mate=None,
			uci_moves=("e2e4", "e7e5"),
			san_moves=("e4", "e5"),
			depth=12,
		)
		for rank in range(1, variations + 1)
	)
	return AnalysisResult(
		fen=chess.STARTING_FEN,
		search_id="s1",
		position_id=position_id,
		depth=12,
		elapsed_ms=50,
		nodes=1000,
		variations=lines,
		status=status,
	)


def _planner(mode: EngineAnnouncementMode, trigger: EngineAnnouncementTrigger = EngineAnnouncementTrigger.EVERY_RESULT):
	return EngineAnnouncementPlanner(EngineAnnouncementPolicy(mode, trigger))


@pytest.mark.parametrize(
	("mode", "expected", "unexpected"),
	[
		(EngineAnnouncementMode.BEST_MOVE, "Best move:", "Suggested line"),
		(EngineAnnouncementMode.EVALUATION, "Best move:", "Suggested line"),
		(EngineAnnouncementMode.LINE, "First choice", None),
	],
)
def test_the_mode_decides_how_much_is_spoken(mode, expected, unexpected) -> None:
	presenter = EngineFeedbackPresenter()
	text = _planner(mode).announcement(_result(), presenter)

	assert text is not None
	assert text.startswith("Analysis complete.")
	assert expected in text
	if unexpected is not None:
		assert unexpected not in text


def test_off_mode_is_silent_until_the_user_asks() -> None:
	presenter = EngineFeedbackPresenter()
	planner = _planner(EngineAnnouncementMode.OFF)

	assert planner.announcement(_result(), presenter) is None
	assert planner.announcement(_result(position_id="p2", variations=0), presenter) is None


def test_request_origin_separates_automatic_speech_from_explicit_branch_queries() -> None:
	presenter = EngineFeedbackPresenter()
	off = _planner(EngineAnnouncementMode.OFF)
	result = _result()

	assert off.announcement_for_origin(AnalysisRequestOrigin.AUTOMATIC, result, presenter) is None
	assert off.announcement_for_origin(AnalysisRequestOrigin.USER_QUERY, result, presenter) is None
	assert _planner(EngineAnnouncementMode.LINE).announcement_for_origin(
		AnalysisRequestOrigin.AUTOMATIC,
		_result(status=AnalysisStatus.PROVISIONAL),
		presenter,
	) is None

	line = _planner(EngineAnnouncementMode.LINE)
	assert line.announcement_for_origin(AnalysisRequestOrigin.AUTOMATIC, result, presenter)
	assert line.announcement_for_origin(AnalysisRequestOrigin.USER_QUERY, result, presenter) is None


def test_history_navigation_suppresses_automatic_speech_until_explicitly_resumed() -> None:
	presenter = EngineFeedbackPresenter()
	planner = _planner(EngineAnnouncementMode.LINE)
	planner.suppress_automatic_speech(True)

	assert planner.announcement_for_origin(AnalysisRequestOrigin.AUTOMATIC, _result(), presenter) is None

	planner.suppress_automatic_speech(False)
	assert planner.announcement_for_origin(AnalysisRequestOrigin.AUTOMATIC, _result(), presenter) is not None


def test_best_move_only_names_the_move_without_evaluation_or_line() -> None:
	presenter = EngineFeedbackPresenter()
	text = _planner(EngineAnnouncementMode.BEST_MOVE).announcement(_result(), presenter)

	assert text == "Analysis complete. Best move: White pawn e4."
	assert "slightly better" not in text


def test_evaluation_mode_keeps_the_evaluation_but_not_the_line() -> None:
	presenter = EngineFeedbackPresenter()
	text = _planner(EngineAnnouncementMode.EVALUATION).announcement(_result(), presenter)

	assert "Best move: White pawn e4." in text
	assert "better" in text or "equal" in text
	assert "Suggested line" not in text


def test_line_mode_follows_the_saved_verbosity() -> None:
	text = _planner(EngineAnnouncementMode.LINE).announcement(
		_result(), EngineFeedbackPresenter(lambda: "detailed")
	)

	assert text is not None
	assert "Suggested line" in text


def test_every_result_repeats_the_same_position_unless_the_trigger_says_once() -> None:
	presenter = EngineFeedbackPresenter()
	repeats = _planner(EngineAnnouncementMode.LINE)
	assert repeats.announcement(_result(), presenter) is not None
	assert repeats.announcement(_result(), presenter) is not None

	once = _planner(EngineAnnouncementMode.LINE, EngineAnnouncementTrigger.POSITION_CHANGE)
	assert once.announcement(_result(), presenter) is not None
	assert once.announcement(_result(), presenter) is None
	assert once.announcement(_result(position_id="p2"), presenter) is not None

	once.reset()
	assert once.announcement(_result(), presenter) is not None


def test_a_result_without_lines_is_reported_unless_announcements_are_off() -> None:
	presenter = EngineFeedbackPresenter()
	empty = _result(variations=0)

	assert "no candidate line" in _planner(EngineAnnouncementMode.LINE).announcement(empty, presenter)
	assert _planner(EngineAnnouncementMode.OFF).announcement(empty, presenter) is None


def test_policy_rejects_unknown_values() -> None:
	with pytest.raises(ValueError):
		EngineAnnouncementPolicy(mode="sometimes")
	with pytest.raises(ValueError):
		EngineAnnouncementPolicy(trigger="whenever")


def test_the_planner_can_be_retuned_without_losing_its_history() -> None:
	presenter = EngineFeedbackPresenter()
	planner = _planner(EngineAnnouncementMode.LINE, EngineAnnouncementTrigger.POSITION_CHANGE)
	assert planner.announcement(_result(), presenter) is not None

	planner.update_policy(EngineAnnouncementPolicy(EngineAnnouncementMode.OFF))
	assert planner.policy.mode is EngineAnnouncementMode.OFF

	planner.update_policy(EngineAnnouncementPolicy(EngineAnnouncementMode.BEST_MOVE))
	assert planner.policy.mode is EngineAnnouncementMode.BEST_MOVE


def test_the_saved_policy_round_trips_through_the_engine_settings() -> None:
	section: dict[str, object] = dict(serialize_engine_options(EngineOptions()))
	section["explorationStageSeconds"] = 10
	section["explorationOverallSeconds"] = 60
	store = EngineSettingsStore(section)

	assert store.current().announcements == EngineAnnouncementPolicy()

	saved = EngineAnnouncementPolicy(
		EngineAnnouncementMode.BEST_MOVE, EngineAnnouncementTrigger.POSITION_CHANGE
	)
	store.save(
		type(store.current())(
			options=EngineOptions(),
			exploration_budgets=ExplorationBudgets(per_stage_seconds=10, overall_seconds=60),
			announcements=saved,
		)
	)

	assert store.current().announcements == saved
	assert section["announceMode"] == "bestMove"
	assert section["announceTrigger"] == "positionChange"


def test_settings_from_an_older_build_default_to_the_line_policy() -> None:
	section: dict[str, object] = dict(serialize_engine_options(EngineOptions()))
	section["explorationStageSeconds"] = 10
	section["explorationOverallSeconds"] = 60
	section["announceMode"] = "not a mode"
	section.pop("announceTrigger", None)

	policy = EngineSettingsStore(section).current().announcements

	assert policy == EngineAnnouncementPolicy()


def test_labels_map_back_to_their_members() -> None:
	for mode, label in ANNOUNCEMENT_MODE_LABELS:
		assert announcement_mode_from_label(label) is mode
	for trigger, label in ANNOUNCEMENT_TRIGGER_LABELS:
		assert announcement_trigger_from_label(label) is trigger
	with pytest.raises(ValueError):
		announcement_mode_from_label("Full line, honestly")
	with pytest.raises(ValueError):
		announcement_trigger_from_label("Now and then")


def test_the_policy_reads_back_in_one_sentence() -> None:
	assert "off" in describe_announcement_policy(EngineAnnouncementPolicy(EngineAnnouncementMode.OFF))
	assert describe_announcement_policy(EngineAnnouncementPolicy()) == (
		"Engine announcements: full line, after every completed analysis."
	)
	assert describe_announcement_policy(
		EngineAnnouncementPolicy(EngineAnnouncementMode.BEST_MOVE, EngineAnnouncementTrigger.POSITION_CHANGE)
	) == "Engine announcements: best move only, once per position."


def test_explicit_evaluation_speaks_first_interim_and_changed_final_once() -> None:
	tracker = ExplicitQueryAnnouncementTracker()
	presenter = EngineFeedbackPresenter()
	interim = _result(status=AnalysisStatus.PROVISIONAL)
	final_same = replace(interim, status=AnalysisStatus.COMPLETE)
	final_changed = replace(
		final_same,
		variations=(replace(final_same.variations[0], score_cp=80),),
	)

	assert tracker.announcement("evaluation", interim, presenter) == (
		"Preliminary. White is slightly better, about 0.3 pawns."
	)
	assert tracker.announcement("evaluation", interim, presenter) is None
	# A subscriber can receive updates from a restarted/shared search with a new
	# search id while the explicit request still targets the same position.
	board = chess.Board()
	board.push_san("e4")
	changed_interim = replace(
		interim,
		fen=board.fen(),
		search_id="s2",
		position_id="p2",
		variations=(replace(interim.variations[0], score_cp=40),),
	)
	assert tracker.announcement("evaluation", changed_interim, presenter) is None
	assert tracker.announcement("evaluation", final_same, presenter) is None
	assert tracker.announcement("evaluation", final_changed, presenter) == (
		"White has a small advantage, about 0.8 pawns."
	)
	assert tracker.announcement("evaluation", final_changed, presenter) is None
	tracker.reset()
	assert tracker.announcement("evaluation", interim, presenter) is not None


def test_explicit_best_move_speaks_a_changed_final_move_but_not_the_same_move_twice() -> None:
	tracker = ExplicitQueryAnnouncementTracker()
	presenter = EngineFeedbackPresenter()
	interim = _result(status=AnalysisStatus.PROVISIONAL)
	final_same = replace(interim, status=AnalysisStatus.COMPLETE)
	final_changed = replace(
		final_same,
		variations=(
			replace(
				final_same.variations[0],
				uci_moves=("d2d4", "d7d5"),
				san_moves=("d4", "d5"),
			),
		),
	)

	first = tracker.announcement("best_move_only:1", interim, presenter)
	assert first is not None and first.startswith("Preliminary. Best move:")
	assert tracker.announcement("best_move_only:1", final_same, presenter) is None
	changed = tracker.announcement("best_move_only:1", final_changed, presenter)
	assert changed == "Best move: White pawn d4."


def test_explicit_branch_best_move_suppresses_interims_and_identical_final() -> None:
	tracker = ExplicitQueryAnnouncementTracker()
	presenter = EngineFeedbackPresenter()
	interim = _result(status=AnalysisStatus.PROVISIONAL)
	changed_interim = replace(
		interim,
		search_id="s2",
		position_id="p2",
		variations=(replace(interim.variations[0], score_cp=80),),
	)
	final_same = replace(interim, status=AnalysisStatus.COMPLETE)

	first = tracker.announcement("best:1", interim, presenter)
	assert first is not None and first.startswith("Preliminary. First choice:")
	assert tracker.announcement("best:1", changed_interim, presenter) is None
	assert tracker.announcement("best:1", final_same, presenter) is None
