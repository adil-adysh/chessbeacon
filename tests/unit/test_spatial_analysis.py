import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.spatial_dsl import parse_spatial_query
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.control_zones import connected_components
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.regions import region_names, resolve_region
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.spatial import SpatialFacts
from globalPlugins.accessibleLichess.accessible_lichess.presentation.spatial import inspect_spatial


def test_region_catalog_and_intersections():
	board = chess.Board()
	assert len(region_names()) == 37
	assert resolve_region(board, ("center",)) == {chess.D4, chess.E4, chess.D5, chess.E5}
	assert len(resolve_region(board, ("extended-center",))) == 16
	assert len(resolve_region(board, ("black-kingside", "dark"))) == 8
	assert resolve_region(board, ("white-territory", "black-territory")) == frozenset()
	assert len(resolve_region(board, ("white-king-zone",))) == 5
	assert len(resolve_region(board, ("white-extended-king-zone",))) == 14
	quadrants = [resolve_region(board, (name,)) for name in (
		"white-queenside", "white-kingside", "black-queenside", "black-kingside",
	)]
	assert sum(map(len, quadrants)) == len(set.union(*(set(q) for q in quadrants))) == 64


def test_region_connectivity_is_coordinate_safe():
	squares = frozenset({chess.A1, chess.B2, chess.B3, chess.H1})
	assert sorted(map(len, connected_components(squares, "orthogonal"))) == [1, 1, 2]
	assert sorted(map(len, connected_components(squares, "diagonal"))) == [1, 1, 2]
	assert sorted(map(len, connected_components(squares, "adjacent"))) == [1, 3]
	assert len(connected_components(frozenset({chess.H1, chess.A2}), "adjacent")) == 2


def test_control_partition_and_piece_filter_keeps_opposing_influence():
	board = chess.Board("4k3/8/4b3/8/4P3/8/8/4K3 w - - 0 1")
	facts = SpatialFacts(board)
	assert sum(facts.partition(frozenset(chess.SQUARES)).values()) == 64
	squares = frozenset({chess.D5})
	assert not facts.control_squares(squares, color=chess.WHITE, classification="exclusive", piece_type=chess.PAWN)
	assert facts.control_squares(squares, color=chess.WHITE, classification="contested", piece_type=chess.PAWN)
	mirrored = SpatialFacts(board.mirror())
	assert facts.metrics(frozenset(chess.SQUARES), chess.WHITE) == mirrored.metrics(
		frozenset(chess.SQUARES), chess.BLACK,
	)


def test_legal_accessibility_includes_en_passant_and_promotion_without_mutation():
	board = chess.Board("4k3/P7/8/3pP3/8/8/8/4K3 w - d6 0 1")
	before = board.fen()
	facts = SpatialFacts(board)
	moves = facts.legal_destinations(frozenset({chess.D6}), movement="captures", occupancy="empty")
	assert [m.san for m in moves] == ["exd6"]
	assert len(facts.legal_destinations(frozenset({chess.A8}))) == 4
	assert board.fen() == before and not board.move_stack


@pytest.mark.parametrize(("command", "args"), [
	("control", ("uncontrolled",)), ("square", ("d5",)), ("access", ("center",)),
	("region", ("quadrants",)), ("space", ("full",)), ("zones", ("exclusive", "full")),
])
def test_spatial_families_are_deterministic(command, args):
	query = parse_spatial_query(command, args)
	result = inspect_spatial(chess.STARTING_FEN, query)
	assert result.summary
	assert result == inspect_spatial(chess.STARTING_FEN, query)
	assert result.open_viewer is ("full" in args)


def test_spatial_filters_and_detail_are_order_independent():
	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import parse_board_command

	first = parse_board_command("control d5 white full")
	second = parse_board_command("control full white d5")
	assert first == second
	assert parse_spatial_query("region", ("dark", "black-kingside", "file-e")) == parse_spatial_query(
		"region", ("file-e", "dark", "black-kingside"),
	)
	with pytest.raises(ValueError, match="Try control d5 black"):
		parse_board_command("control d5 occupied")
	assert resolve_region(chess.Board(), ("dark", "black-kingside", "file-e")) == {chess.E5, chess.E7}


def test_spatial_access_reports_an_explicit_request_for_the_other_side():
	query = parse_spatial_query("access", ("black", "center"))
	assert "unavailable for Black" in inspect_spatial(chess.STARTING_FEN, query).summary


def test_filtered_control_speech_keeps_exact_count_and_complete_ranked_membership():
	query = parse_spatial_query("control", ("white", "exclusive"))
	result = inspect_spatial(chess.STARTING_FEN, query)

	assert "22 squares" in result.summary
	assert "Rank 1: b1 through g1" in result.summary
	assert "Rank 2: a2 through h2" in result.summary
	assert "Rank 3: a3 through h3" in result.summary
	assert "more" not in result.summary
	assert result.semantic is not None
	assert len(result.semantic.matching_squares) == 22
	assert len(set(result.semantic.matching_squares)) == 22


def test_brief_and_empty_filtered_control_results_preserve_query_scope():
	brief = inspect_spatial(
		chess.STARTING_FEN,
		parse_spatial_query("control", ("white", "exclusive", "brief")),
	)
	empty = inspect_spatial(
		chess.STARTING_FEN,
		parse_spatial_query("control", ("white", "exclusive", "black-territory")),
	)

	assert "22 squares" in brief.summary
	assert "Black controls" not in brief.summary
	assert "no matching squares" in empty.summary.lower()
	assert "controls" not in empty.summary.lower().replace("no matching squares", "")


def test_small_region_default_reports_exact_occupancy_control_and_legal_access():
	fen = "4k3/8/4p3/3pP3/8/3P4/8/4K3 w - - 0 1"
	result = inspect_spatial(fen, parse_spatial_query("region", ("center",)))

	assert "White pawn on e5" in result.summary
	assert "Black pawn on d5" in result.summary
	assert "d4 and e4 are empty" in result.summary
	assert "Controlled only by White" in result.summary or "Controlled only by Black" in result.summary
	assert "can legally move" in result.summary
	assert result.semantic is not None
	assert len(result.semantic.region_squares) == 4
	assert len(result.semantic.legal_moves) >= 1


def test_filtered_zone_default_includes_each_zone_membership():
	fen = "4k3/8/8/8/8/8/8/4K3 w - - 0 1"
	result = inspect_spatial(fen, parse_spatial_query("zones", ("uncontrolled", "center")))

	assert "zone" in result.summary.lower()
	assert "d4" in result.summary
	assert "e4" in result.summary
	assert "d5 through e5" in result.summary
	assert "more" not in result.summary.lower()
	assert result.semantic is not None
	assert sum(len(zone.squares) for zone in result.semantic.zones) == 4


@pytest.mark.parametrize(("command", "args"), [
	("control", ("white", "exclusive", "center")),
	("square", ("d5",)),
	("access", ("center",)),
	("region", ("center",)),
	("space", ("center",)),
	("zones", ("uncontrolled", "center")),
])
def test_spatial_detail_levels_share_the_same_structured_facts(command, args):
	default = inspect_spatial(chess.STARTING_FEN, parse_spatial_query(command, args))
	full = inspect_spatial(chess.STARTING_FEN, parse_spatial_query(command, (*args, "full")))

	assert default.semantic is not None
	assert full.semantic == default.semantic
	assert not default.open_viewer
	assert full.open_viewer
