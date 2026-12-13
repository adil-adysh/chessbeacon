"""One precedence rule decides the displayed board position."""

from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.displayed_position import (
	DisplayBranch,
	DisplayOverride,
	DisplayPreview,
	resolve_display_position,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
	InteractionMode,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import (
	DisplayKind,
	PositionRef,
	SourceIdentity,
)

_START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
_AFTER_E4_FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
_AFTER_D4_FEN = "rnbqkbnr/pppppppp/8/8/3P4/8/PPP1PPPP/RNBQKBNR b KQkq - 0 1"


def _resolve(**overrides):
	arguments = {
		"source_id": SourceIdentity("source-1"),
		"source_cursor_id": "source:cursor-0",
		"source_fen": _START_FEN,
		"focused_square": "e4",
		"white_at_bottom": True,
		"mode": InteractionMode.VIEW,
	}
	arguments.update(overrides)
	return resolve_display_position(**arguments)


def test_the_source_position_is_displayed_by_default() -> None:
	display = _resolve()

	assert display.kind is DisplayKind.SOURCE
	assert display.position.fen == _START_FEN
	assert display.position.cursor_id == "source:cursor-0"
	assert display.focused_square == "e4"
	assert display.white_at_bottom is True


def test_an_engine_preview_wins_over_every_other_fact() -> None:
	display = _resolve(
		mode=InteractionMode.ANALYZE,
		preview=DisplayPreview("branch-node", 2, 3, _AFTER_D4_FEN),
		branch=DisplayBranch("branch-current", _AFTER_E4_FEN),
		override=DisplayOverride("restored", _START_FEN),
	)

	assert display.kind is DisplayKind.ENGINE_PREVIEW
	assert display.position.fen == _AFTER_D4_FEN
	assert display.position.cursor_id == "branch-node:pv:2:3"


def test_the_analysis_branch_wins_over_an_override_only_in_analyze_mode() -> None:
	analyze = _resolve(
		mode=InteractionMode.ANALYZE,
		branch=DisplayBranch("branch-current", _AFTER_E4_FEN),
		override=DisplayOverride("restored", _AFTER_D4_FEN),
	)
	assert analyze.kind is DisplayKind.ANALYSIS_BRANCH
	assert analyze.position.cursor_id == "branch-current"
	assert analyze.position.fen == _AFTER_E4_FEN

	view = _resolve(
		mode=InteractionMode.VIEW,
		branch=DisplayBranch("branch-current", _AFTER_E4_FEN),
		override=DisplayOverride("restored", _AFTER_D4_FEN),
	)
	assert view.kind is DisplayKind.SOURCE
	assert view.position.cursor_id == "restored"
	assert view.position.fen == _AFTER_D4_FEN


def test_an_override_wins_over_the_source_and_keeps_source_identity() -> None:
	display = _resolve(override=DisplayOverride("analysis-source", _AFTER_D4_FEN))

	assert display.kind is DisplayKind.SOURCE
	assert display.position.cursor_id == "analysis-source"
	assert display.position.fen == _AFTER_D4_FEN
	assert display.position.source_id == SourceIdentity("source-1")


def test_focus_and_orientation_are_propagated_in_every_case() -> None:
	for mode, preview, branch, override in (
		(InteractionMode.VIEW, None, None, None),
		(InteractionMode.ANALYZE, None, DisplayBranch("branch", _AFTER_E4_FEN), None),
		(InteractionMode.VIEW, DisplayPreview("node", 1, 2, _AFTER_D4_FEN), None, None),
		(InteractionMode.VIEW, None, None, DisplayOverride("view", _AFTER_E4_FEN)),
	):
		display = _resolve(
			mode=mode,
			preview=preview,
			branch=branch,
			override=override,
			focused_square="a1",
			white_at_bottom=False,
		)
		assert display.focused_square == "a1"
		assert display.white_at_bottom is False
		assert display.position.source_id == SourceIdentity("source-1")


@pytest.mark.parametrize(
	"factory",
	[
		lambda: DisplayPreview(" ", 1, 0, _START_FEN),
		lambda: DisplayPreview("node", 0, 0, _START_FEN),
		lambda: DisplayPreview("node", 1, -1, _START_FEN),
		lambda: DisplayPreview("node", 1, 0, "not a fen"),
		lambda: DisplayBranch(" ", _START_FEN),
		lambda: DisplayBranch("node", "not a fen"),
		lambda: DisplayOverride("", _START_FEN),
		lambda: DisplayOverride("view", "not a fen"),
	],
)
def test_display_facts_are_validated(factory) -> None:
	with pytest.raises(ValueError):
		factory()


def test_display_position_references_the_displayed_cursor_not_the_source_cursor() -> None:
	display = _resolve(
		mode=InteractionMode.ANALYZE,
		branch=DisplayBranch("branch-current", _AFTER_E4_FEN),
	)

	assert isinstance(display.position, PositionRef)
	assert display.position.cursor_id != "source:cursor-0"
	assert display.position.same_analysis_target(
		PositionRef(SourceIdentity("source-1"), "branch-current", _AFTER_E4_FEN)
	)
