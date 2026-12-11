import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.control_zones import (
	Connectivity,
	ControlFilter,
	OccupancyFilter,
	all_control_zones,
	are_connected,
	connected_components,
	connected_neighbors,
	control_zones_for,
	default_connectivity,
	filter_control_squares,
	matches_control_filter,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.spatial import (
	ControlClass,
	SpatialFacts,
)


def test_connected_neighbors_and_are_connected():
	assert connected_neighbors(chess.D4, Connectivity.ORTHOGONAL) == (
		chess.C4,
		chess.D3,
		chess.D5,
		chess.E4,
	)
	assert connected_neighbors(chess.D4, Connectivity.DIAGONAL) == (
		chess.C3,
		chess.C5,
		chess.E3,
		chess.E5,
	)
	assert len(connected_neighbors(chess.D4, Connectivity.ADJACENT)) == 8

	# Corner clipping on a1
	assert connected_neighbors(chess.A1, "orthogonal") == (chess.A2, chess.B1)
	assert connected_neighbors(chess.A1, "diagonal") == (chess.B2,)
	assert connected_neighbors(chess.A1, "adjacent") == (chess.A2, chess.B1, chess.B2)

	assert are_connected(chess.D4, chess.D5, "orthogonal") is True
	assert are_connected(chess.D4, chess.E5, "orthogonal") is False
	assert are_connected(chess.D4, chess.E5, "diagonal") is True
	assert are_connected(chess.D4, chess.E5, "adjacent") is True
	assert are_connected(chess.D4, chess.D4, "adjacent") is False


def test_connected_components_models_and_ordering():
	assert connected_components((), "orthogonal") == ()
	assert connected_components([chess.E4], "diagonal") == (frozenset({chess.E4}),)

	center = {chess.D4, chess.E4, chess.D5, chess.E5}
	assert connected_components(center, "orthogonal") == (frozenset(center),)
	assert connected_components(center, "adjacent") == (frozenset(center),)
	diag_center = connected_components(center, "diagonal")
	assert diag_center == (
		frozenset({chess.D4, chess.E5}),
		frozenset({chess.D5, chess.E4}),
	)

	# Orthogonal separates diagonal chains; diagonal & adjacent merge them
	diag_chain = {chess.C3, chess.D4, chess.E5}
	assert len(connected_components(diag_chain, "orthogonal")) == 3
	assert connected_components(diag_chain, "diagonal") == (frozenset(diag_chain),)
	assert connected_components(diag_chain, "adjacent") == (frozenset(diag_chain),)

	# Spec example ordering: largest first, ties broken by algebraic square order
	zone_squares = {
		chess.A3, chess.A4, chess.B3, chess.B4,
		chess.D4, chess.D5, chess.E4, chess.E5,
		chess.G6, chess.G7,
	}
	assert connected_components(zone_squares, Connectivity.ORTHOGONAL) == (
		frozenset({chess.A3, chess.A4, chess.B3, chess.B4}),
		frozenset({chess.D4, chess.D5, chess.E4, chess.E5}),
		frozenset({chess.G6, chess.G7}),
	)


def test_connected_components_validation():
	with pytest.raises(ValueError):
		connected_components([64], "orthogonal")
	with pytest.raises(ValueError):
		connected_components([-1], "orthogonal")
	with pytest.raises(ValueError):
		connected_components([True], "orthogonal")
	with pytest.raises(ValueError):
		connected_components([chess.D4], "knight")
	with pytest.raises(TypeError):
		connected_components("d4", "orthogonal")  # type: ignore[arg-type]


def test_default_connectivity_follows_region_color_complexes():
	board = chess.Board()
	assert default_connectivity(board, ()) is Connectivity.ORTHOGONAL
	assert default_connectivity(board, ("center",)) is Connectivity.ORTHOGONAL
	assert default_connectivity(board, ("black-kingside",)) is Connectivity.ORTHOGONAL
	assert default_connectivity(board, ("light",)) is Connectivity.DIAGONAL
	assert default_connectivity(board, ("black-dark",)) is Connectivity.DIAGONAL
	assert default_connectivity(board, ("black-kingside", "dark")) is Connectivity.DIAGONAL


def test_four_category_control_partition_and_filters():
	board = chess.Board("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/2N2N2/PPPP1PPP/R1BQKB1R w KQkq - 2 3")
	facts = SpatialFacts(board)
	all_sq = frozenset(chess.SQUARES)

	partition = facts.partition(all_sq)
	assert sum(partition.values()) == 64

	zones_by_class = all_control_zones(board, facts=facts)
	assert set(zones_by_class) == set(ControlClass)
	covered: list[chess.Square] = []
	for control_class, zones in zones_by_class.items():
		class_squares = frozenset().union(*(zone.squares for zone in zones)) if zones else frozenset()
		assert len(class_squares) == partition[control_class]
		covered.extend(class_squares)
	assert len(covered) == 64
	assert frozenset(covered) == all_sq

	# Superior vs balanced
	# On d5: White has Nc3, Nf3, Pe4 (3)? Wait: Nf3 attacks e5/d4/g5/h4/g1/e1/h2; Nc3 attacks d5, e4, b5, a4, b1, d1, e2; Pe4 attacks d5, f5 -> White has 2 (Nc3, Pe4).
	# Black on d5: Nc6? Nc6 attacks b8, d8, e7, e5, d4, b4, a5, a7 (not d5). Qd8 attacks d7, d6, d5! Wait: pawn on d7 blocks Qd8? No, d7 pawn is on d7, so Qd8 does NOT attack d5!
	# Let's check e4: White has Nc3? No, Nc3 doesn't attack e4? Wait: c3 -> e4 IS a knight move (+2 file, +1 rank)! White also has Bd3? No, Bf1 on f1. Qd1? blocked by e2? No, e2 moved to e4! So Qd1->e2->f3(blocked by Nf3), d1->d4.
	# Let's verify balanced / superior directly from facts.controls
	balanced = filter_control_squares(facts, all_sq, ControlFilter.BALANCED)
	white_sup = filter_control_squares(facts, all_sq, ControlFilter.WHITE_SUPERIOR)
	black_sup = filter_control_squares(facts, all_sq, ControlFilter.BLACK_SUPERIOR)
	uncontrolled = filter_control_squares(facts, all_sq, ControlFilter.UNCONTROLLED)
	assert balanced.isdisjoint(white_sup)
	assert balanced.isdisjoint(black_sup)
	assert white_sup.isdisjoint(black_sup)
	assert balanced | white_sup | black_sup | uncontrolled == all_sq


def test_piece_type_filter_preserves_full_control_classification():
	# d5 is controlled by White pawn e4 AND Black knight f6 -> contested, NOT white-exclusive.
	# f5 is controlled ONLY by White pawn e4 -> white-exclusive.
	board = chess.Board("4k3/8/5n2/8/4P3/8/8/4K3 w - - 0 1")
	facts = SpatialFacts(board)
	all_sq = frozenset(chess.SQUARES)

	white_pawn_sq = filter_control_squares(facts, all_sq, ControlFilter.WHITE, piece_type=chess.PAWN)
	assert white_pawn_sq == frozenset({chess.D5, chess.F5})

	white_excl_pawn = filter_control_squares(
		facts, all_sq, ControlFilter.WHITE_EXCLUSIVE, piece_type=chess.PAWN
	)
	assert chess.D5 not in white_excl_pawn
	assert chess.F5 in white_excl_pawn

	contested_pawn = filter_control_squares(
		facts, all_sq, ControlFilter.CONTESTED, piece_type=chess.PAWN
	)
	assert chess.D5 in contested_pawn

	assert matches_control_filter(
		facts.controls[chess.F5], ControlFilter.WHITE_EXCLUSIVE, occupancy=OccupancyFilter.EMPTY
	)
	assert not matches_control_filter(
		facts.controls[chess.F5], ControlFilter.WHITE_EXCLUSIVE, occupancy=OccupancyFilter.OCCUPIED
	)


def test_control_zones_facts_and_connectivity_override():
	# White queen on b2 controls a1, a2, a3, b1, b3, c1, c2, c3, etc., plus bishop on c1 / pawns.
	# Simpler position: two isolated white pawns on b3 and d3 control a4, c4, e4 (all on same rank,
	# orthogonal gaps at b4/d4; diagonally? no, rank 4 only). Let's test bishop diagonal control!
	board = chess.Board("4k3/8/8/8/8/8/1B6/4K3 w - - 0 1")
	before_fen = board.fen()

	# White bishop on b2 controls dark squares a1, a3, c1, c3, d4, e5, f6, g7, h8 (all diagonally connected!)
	# Restrict to black-dark -> default connectivity is DIAGONAL, so e5, f6, g7, h8 form 1 diagonal zone!
	diag_zones = control_zones_for(
		board,
		ControlFilter.WHITE_EXCLUSIVE,
		regions=("black-dark",),
		piece_type=chess.BISHOP,
	)
	assert len(diag_zones) == 1
	zone = diag_zones[0]
	assert zone.connectivity is Connectivity.DIAGONAL
	assert zone.squares == frozenset({chess.E5, chess.F6, chess.G7, chess.H8})
	assert zone.ordered_squares == (chess.E5, chess.F6, chess.G7, chess.H8)
	assert zone.size == 4
	assert "black-dark" in zone.location_regions
	assert zone.occupants == ()
	assert zone.white_pawn_squares == ()
	assert any(dest.move.to_square == chess.E5 for dest in zone.legal_destinations)

	# Override connectivity to ORTHOGONAL: e5, f6, g7, h8 become 4 separate size-1 zones!
	ortho_zones = control_zones_for(
		board,
		ControlFilter.WHITE_EXCLUSIVE,
		regions=("black-dark",),
		connectivity=Connectivity.ORTHOGONAL,
		piece_type=chess.BISHOP,
	)
	assert len(ortho_zones) == 4
	assert all(item.size == 1 and item.connectivity is Connectivity.ORTHOGONAL for item in ortho_zones)
	assert board.fen() == before_fen


def test_control_zones_reports_occupants_pawn_influence_and_legal_destinations():
	# White pawns on c3/e3 control b4, d4, f4; Black pawn on d5 controls c4, e4;
	# Black knight on b4 occupies b4 (occupied, controlled by White c3 pawn and Black pieces).
	board = chess.Board("4k3/8/8/3p4/1n6/2P1P3/8/4K3 w - - 0 1")
	zones = control_zones_for(board, ControlFilter.WHITE_EXCLUSIVE, regions=("rank-4",))
	# b4: controlled by White pawn c3 (and Black knight b4 doesn't control its own square;
	# Black pawn d5 controls c4/e4). So b4 is white-exclusive and occupied by Black knight!
	# d4: controlled by White pawns c3, e3 (white-exclusive, empty, reachable by nothing legal).
	# f4: controlled by White pawn e3 (white-exclusive, empty).
	assert [zone.ordered_squares for zone in zones] == [(chess.B4,), (chess.D4,), (chess.F4,)]
	b4_zone = zones[0]
	assert b4_zone.occupants == ((chess.B4, chess.Piece(chess.KNIGHT, chess.BLACK)),)
	assert b4_zone.white_pawn_squares == (chess.B4,)
	assert b4_zone.black_pawn_squares == ()
	assert [dest.san for dest in b4_zone.legal_destinations] == ["cxb4"]


def test_control_zones_color_symmetry():
	board = chess.Board("r1bqk2r/pppp1ppp/2n2n2/4p3/1bB1P3/2N2N2/PPPP1PPP/R1BQK2R w KQkq - 4 4")
	mirrored = board.mirror()

	white_zones = control_zones_for(board, ControlFilter.WHITE_EXCLUSIVE)
	black_mirrored_zones = control_zones_for(mirrored, ControlFilter.BLACK_EXCLUSIVE)
	assert {
		frozenset(chess.square_mirror(sq) for sq in zone.squares)
		for zone in white_zones
	} == {zone.squares for zone in black_mirrored_zones}

	contested = control_zones_for(board, ControlFilter.CONTESTED)
	contested_mirrored = control_zones_for(mirrored, ControlFilter.CONTESTED)
	assert {
		frozenset(chess.square_mirror(sq) for sq in zone.squares)
		for zone in contested
	} == {zone.squares for zone in contested_mirrored}
