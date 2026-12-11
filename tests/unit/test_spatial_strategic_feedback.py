import chess
from globalPlugins.accessibleLichess.accessible_lichess.application.spatial_dsl import parse_spatial_query
from globalPlugins.accessibleLichess.accessible_lichess.presentation.spatial import inspect_spatial


def _inspect(action, args, fen=chess.STARTING_FEN):
	return inspect_spatial(fen, parse_spatial_query(action, args))


def test_region_default_says_occupancy_exclusive_empty_and_legal_entries():
	fen = "4k3/8/8/3pP3/8/8/8/4K3 w - - 0 1"
	result = _inspect("region", ("center",), fen)
	assert "White pawn on e5" in result.summary
	assert "Black pawn on d5" in result.summary
	assert "Black alone controls 1 empty square: e4" in result.summary
	assert "White has no legal moves into the region" in result.summary
	assert "Control distribution" not in result.summary


def test_space_default_reports_truthful_difference_with_locations():
	fen = "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"
	result = _inspect("space", ("white-territory",), fen)
	assert "White controls" in result.summary
	assert "more squares in the kingside part of white-territory" in result.summary
	assert "controlled squares" not in result.summary


def test_zones_default_names_largest_zone_and_representative_squares():
	result = _inspect("zones", ("white", "exclusive", "empty"))
	assert "Largest white-exclusive zone" in result.summary
	assert "squares" in result.summary
	assert "Includes" in result.summary
	assert len(result.summary) < 250


def test_filtered_zone_brief_speaks_count_and_leaves_membership_in_default():
	args = ("white", "exclusive", "empty")
	brief = _inspect("zones", (*args, "brief"))
	default = _inspect("zones", args)

	assert "White-exclusive: 1 zone." in brief.summary
	assert "Includes" not in brief.summary
	assert "a3 through h3" in default.summary
	assert brief.semantic == default.semantic


def test_full_region_space_and_zone_keep_detailed_native_report():
	for action, args in (
		("region", ("center", "full")),
		("space", ("white-territory", "full")),
		("zones", ("white", "exclusive", "full")),
	):
		result = _inspect(action, args)
		assert result.open_viewer
		assert result.details and len(result.details.splitlines()) > 1


def test_brief_region_space_and_zones_prioritize_one_finding():
	fen = "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"
	for action, args in (("region", ("center",)), ("space", ("white-territory",)), ("zones", ())):
		default = _inspect(action, args, fen)
		brief = _inspect(action, (*args, "brief"), fen)
		assert len(brief.summary) < len(default.summary)
