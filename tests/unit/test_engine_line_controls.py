from types import SimpleNamespace

from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_line_controls import (
	project_engine_line_controls,
)


def _viewer(current_ply: int, moves: tuple[str, ...] = ("e2e4", "e7e5")) -> SimpleNamespace:
	return SimpleNamespace(current_ply=current_ply, selected_line=SimpleNamespace(uci_moves=moves))


def test_no_engine_line_hides_preview_navigation() -> None:
	controls = project_engine_line_controls(None)

	assert controls.visible is False
	assert controls.previous_enabled is False
	assert controls.next_enabled is False
	assert controls.return_enabled is False


def test_start_of_line_allows_next_but_not_previous() -> None:
	controls = project_engine_line_controls(_viewer(0))

	assert controls.visible is True
	assert controls.previous_enabled is False
	assert controls.next_enabled is True
	assert controls.return_enabled is False


def test_middle_of_line_allows_both_directions() -> None:
	controls = project_engine_line_controls(_viewer(1))

	assert controls.previous_enabled is True
	assert controls.next_enabled is True
	assert controls.return_enabled is True


def test_end_of_line_allows_previous_but_not_next() -> None:
	controls = project_engine_line_controls(_viewer(2))

	assert controls.previous_enabled is True
	assert controls.next_enabled is False
	assert controls.return_enabled is True


def test_empty_line_has_no_navigation() -> None:
	controls = project_engine_line_controls(_viewer(0, ()))

	assert controls.visible is True
	assert controls.previous_enabled is False
	assert controls.next_enabled is False
	assert controls.return_enabled is False
