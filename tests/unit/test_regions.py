import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.regions import (
	ALL_SQUARES,
	FILE_REGION_NAMES,
	NAMED_REGION_NAMES,
	QUADRANT_NAMES,
	RANK_REGION_NAMES,
	containing_regions,
	is_region_name,
	is_single_color_region,
	is_single_color_squares,
	king_zone,
	region_names,
	regions_for_square,
	resolve_region,
)


def test_region_names_catalog_counts_and_uniqueness():
	names = region_names()
	assert len(NAMED_REGION_NAMES) == 21
	assert len(FILE_REGION_NAMES) == 8
	assert len(RANK_REGION_NAMES) == 8
	assert len(names) == 37
	assert len(set(names)) == 37
	assert all(is_region_name(name) for name in names)


def test_geographical_regions_exact_membership_and_counts():
	board = chess.Board()
	assert resolve_region(board, ("board",)) == ALL_SQUARES
	assert len(resolve_region(board, ("board",))) == 64

	center = resolve_region(board, ("center",))
	assert center == frozenset({chess.D4, chess.E4, chess.D5, chess.E5})

	ext_center = resolve_region(board, ("extended-center",))
	assert len(ext_center) == 16
	assert center < ext_center
	assert chess.C3 in ext_center and chess.F6 in ext_center
	assert chess.B2 not in ext_center and chess.G7 not in ext_center

	queenside = resolve_region(board, ("queenside",))
	kingside = resolve_region(board, ("kingside",))
	assert len(queenside) == 32
	assert len(kingside) == 32
	assert queenside.isdisjoint(kingside)
	assert queenside | kingside == ALL_SQUARES

	white_territory = resolve_region(board, ("white-territory",))
	black_territory = resolve_region(board, ("black-territory",))
	assert len(white_territory) == 32
	assert len(black_territory) == 32
	assert white_territory.isdisjoint(black_territory)
	assert white_territory | black_territory == ALL_SQUARES


def test_quadrants_partition_the_board():
	board = chess.Board()
	quadrants = [resolve_region(board, (name,)) for name in QUADRANT_NAMES]
	for quadrant in quadrants:
		assert len(quadrant) == 16
	for idx, first in enumerate(quadrants):
		for second in quadrants[idx + 1:]:
			assert first.isdisjoint(second)
	assert frozenset().union(*quadrants) == ALL_SQUARES
	assert chess.A1 in quadrants[0]
	assert chess.H4 in quadrants[1]
	assert chess.A8 in quadrants[2]
	assert chess.H8 in quadrants[3]


def test_color_complex_regions():
	board = chess.Board()
	light = resolve_region(board, ("light",))
	dark = resolve_region(board, ("dark",))
	assert len(light) == 32
	assert len(dark) == 32
	assert light.isdisjoint(dark)
	assert light | dark == ALL_SQUARES

	assert chess.A1 in dark
	assert chess.H1 in light
	assert chess.D5 in light
	assert chess.E5 in dark

	complexes = [
		resolve_region(board, (name,))
		for name in ("white-light", "white-dark", "black-light", "black-dark")
	]
	for region in complexes:
		assert len(region) == 16
	assert frozenset().union(*complexes) == ALL_SQUARES


def test_files_and_ranks_cover_board():
	board = chess.Board()
	files = [resolve_region(board, (name,)) for name in FILE_REGION_NAMES]
	ranks = [resolve_region(board, (name,)) for name in RANK_REGION_NAMES]
	assert all(len(file_sq) == 8 for file_sq in files)
	assert all(len(rank_sq) == 8 for rank_sq in ranks)
	assert frozenset().union(*files) == ALL_SQUARES
	assert frozenset().union(*ranks) == ALL_SQUARES
	assert resolve_region(board, ("file-c",)) == frozenset(
		chess.square(2, rank_idx) for rank_idx in range(8)
	)
	assert resolve_region(board, ("rank-7",)) == frozenset(
		chess.square(file_idx, 6) for file_idx in range(8)
	)


def test_king_zones_boundaries_dynamic_updates_and_symmetry():
	board = chess.Board("4k3/8/8/8/3K4/8/8/8 w - - 0 1")
	before_fen = board.fen()

	white_kz = resolve_region(board, ("white-king-zone",))
	assert len(white_kz) == 8
	assert chess.D4 not in white_kz
	assert white_kz == frozenset({
		chess.C3, chess.D3, chess.E3,
		chess.C4, chess.E4,
		chess.C5, chess.D5, chess.E5,
	})

	white_ext = resolve_region(board, ("white-extended-king-zone",))
	assert len(white_ext) == 24
	assert chess.D4 not in white_ext
	assert white_kz < white_ext

	black_kz = resolve_region(board, ("black-king-zone",))
	assert len(black_kz) == 5
	assert chess.E8 not in black_kz
	assert black_kz == frozenset({chess.D8, chess.F8, chess.D7, chess.E7, chess.F7})

	black_ext = resolve_region(board, ("black-extended-king-zone",))
	assert len(black_ext) == 14
	assert chess.E8 not in black_ext

	# Corner clipping
	corner_board = chess.Board("7k/8/8/8/8/8/8/K7 w - - 0 1")
	assert resolve_region(corner_board, ("white-king-zone",)) == frozenset({chess.A2, chess.B1, chess.B2})
	assert len(resolve_region(corner_board, ("white-extended-king-zone",))) == 8
	assert resolve_region(corner_board, ("black-king-zone",)) == frozenset({chess.G8, chess.G7, chess.H7})
	assert len(resolve_region(corner_board, ("black-extended-king-zone",))) == 8

	# Dynamic update after king moves
	moved_board = board.copy(stack=False)
	moved_board.push_san("Kd5")
	assert chess.D5 not in resolve_region(moved_board, ("white-king-zone",))
	assert chess.D4 in resolve_region(moved_board, ("white-king-zone",))

	# Missing king returns empty frozenset
	empty_board = chess.Board.empty()
	assert king_zone(empty_board, chess.WHITE) == frozenset()
	assert resolve_region(empty_board, ("black-extended-king-zone",)) == frozenset()

	# Color symmetry on mirrored board
	mirrored = board.mirror()
	assert resolve_region(mirrored, ("black-king-zone",)) == frozenset(
		chess.square_mirror(sq) for sq in white_kz
	)
	assert board.fen() == before_fen


def test_region_composition_order_independence_and_empty_intersections():
	board = chess.Board()
	black_kingside_dark = resolve_region(board, ("black-kingside", "dark"))
	assert black_kingside_dark == frozenset({
		chess.E5, chess.G5, chess.F6, chess.H6,
		chess.E7, chess.G7, chess.F8, chess.H8,
	})
	assert black_kingside_dark == resolve_region(board, ("dark", "black-kingside"))

	assert resolve_region(board, ("center", "black-territory")) == frozenset({chess.D5, chess.E5})
	assert resolve_region(board, ("file-c", "black-territory")) == frozenset({
		chess.C5, chess.C6, chess.C7, chess.C8,
	})
	assert resolve_region(board, ("rank-7", "light")) == frozenset({
		chess.B7, chess.D7, chess.F7, chess.H7,
	})

	# Empty intersections
	assert resolve_region(board, ("white-territory", "black-territory")) == frozenset()
	assert resolve_region(board, ("light", "dark")) == frozenset()
	assert resolve_region(board, ("center", "file-a")) == frozenset()
	assert resolve_region(board, ("white-light", "black-dark")) == frozenset()

	# Empty tuple returns full board; case/whitespace normalized
	assert resolve_region(board, ()) == ALL_SQUARES
	assert resolve_region(board, (" Center ", "BLACK-TERRITORY")) == frozenset({chess.D5, chess.E5})


@pytest.mark.parametrize(
	"invalid_name",
	["a1:d4", "c3-f6", "a1d4", "e4:e5", "quadrants", "custom", "file-z", "rank-9", ""],
)
def test_custom_rectangles_and_unknown_regions_are_rejected(invalid_name):
	board = chess.Board()
	assert not is_region_name(invalid_name)
	with pytest.raises(ValueError):
		resolve_region(board, (invalid_name,))


def test_resolve_region_rejects_single_string_argument():
	board = chess.Board()
	with pytest.raises(TypeError):
		resolve_region(board, "center")  # type: ignore[arg-type]


def test_single_color_detection_and_square_membership():
	board = chess.Board()
	assert is_single_color_region(board, ("light",)) is True
	assert is_single_color_region(board, ("black-dark",)) is True
	assert is_single_color_region(board, ("black-kingside", "dark")) is True
	assert is_single_color_region(board, ("center",)) is False
	assert is_single_color_region(board, ("black-kingside",)) is False
	assert is_single_color_region(board, ("white-king-zone",)) is False
	assert is_single_color_region(board, ()) is False
	assert is_single_color_squares(()) is False

	d5_regions = regions_for_square(board, chess.D5)
	for expected in (
		"center",
		"extended-center",
		"queenside",
		"black-territory",
		"black-queenside",
		"light",
		"black-light",
		"file-d",
		"rank-5",
		"board",
	):
		assert expected in d5_regions

	assert containing_regions(board, frozenset({chess.D4, chess.E4, chess.D5, chess.E5}))[0] == "center"
	assert containing_regions(
		board, frozenset({chess.A3, chess.A4, chess.B3, chess.B4})
	)[0] == "white-queenside"
