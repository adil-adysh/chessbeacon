import chess
from globalPlugins.accessibleLichess.accessible_lichess.application.spatial_dsl import parse_spatial_query
from globalPlugins.accessibleLichess.accessible_lichess.presentation.spatial import inspect_spatial


def _inspect(fen, command, *args):
	return inspect_spatial(fen, parse_spatial_query(command, args))


def test_square_default_says_occupancy_geometric_actors_and_legal_access():
	board = chess.Board("7k/8/8/3p4/4P3/8/8/K7 w - - 0 1")
	result = _inspect(board.fen(), "square", "d5")

	assert "Black pawn" in result.summary
	assert "pawn on e4" in result.summary
	assert "black pawn on e4" not in result.summary
	assert "e4" in result.summary
	assert "exd5" in result.summary
	assert "regions:" not in result.summary.lower()


def test_square_full_retains_exhaustive_controller_and_region_report():
	board = chess.Board("7k/8/8/3p4/4P3/8/8/K7 w - - 0 1")
	result = _inspect(board.fen(), "square", "d5", "full")

	assert result.open_viewer
	assert "Pawn controllers:" in result.details
	assert "Regions:" in result.details
	assert "exd5" in result.details


def test_control_brief_names_small_matching_square_set_and_preserves_filters():
	fen = "7k/8/8/8/8/8/8/K3R3 w - - 0 1"
	result = _inspect(fen, "control", "white", "exclusive", "empty", "center", "brief")

	assert "2 empty squares controlled by White alone in center." in result.summary
	assert "e4" in result.summary


def test_control_broad_query_reports_useful_distribution_without_square_dump():
	result = _inspect(chess.STARTING_FEN, "control", "brief")

	assert "same number of squares" in result.summary
	assert "Contested:" in result.details
	assert len(result.summary) < 300


def test_access_default_groups_legal_origins_by_destination_without_truncating_output():
	result = _inspect(chess.STARTING_FEN, "access")
	brief = _inspect(chess.STARTING_FEN, "access", "brief")

	assert "D4: pawn from d2." in result.summary
	assert "E4: pawn from e2." in result.summary
	assert "A3:" in result.summary
	assert "A4:" in result.summary
	assert "more destinations" not in result.summary
	assert "H4: pawn from h2." in result.summary
	assert brief.summary == "White can reach 16 squares with 20 legal moves."
	assert "h4" in result.details


def test_access_special_legal_moves_remain_identifiable():
	board = chess.Board("4k3/P7/8/3pP3/8/8/8/4K3 w - d6 0 1")
	result = _inspect(board.fen(), "access", "d6", "brief")

	assert "exd6" in result.summary
	assert "e5" in result.summary


def test_explicit_square_lists_all_matching_controllers_and_legal_origins():
	board = chess.Board.empty()
	board.set_piece_at(chess.A1, chess.Piece(chess.KING, chess.WHITE))
	board.set_piece_at(chess.H8, chess.Piece(chess.KING, chess.BLACK))
	origins = (chess.C2, chess.E2, chess.B3, chess.F3, chess.B5, chess.F5, chess.C6, chess.E6)
	for origin in origins:
		board.set_piece_at(origin, chess.Piece(chess.KNIGHT, chess.WHITE))

	control = _inspect(board.fen(), "control", "d4")
	access = _inspect(board.fen(), "access", "d4")

	for origin in map(chess.square_name, origins):
		assert f"knight on {origin}" in control.summary
		assert f"knight from {origin}" in access.summary
	assert access.semantic is not None
	assert access.semantic.matching_squares == (chess.D4,)
	assert len(access.semantic.legal_moves) == len(origins)


def test_square_is_concise_in_brief_and_reports_unavailable_access_for_other_side():
	fen = "7k/8/8/3p4/4P3/8/8/K7 w - - 0 1"
	brief = _inspect(fen, "square", "d5", "brief")
	assert brief.summary == "D5 is occupied by a Black pawn and controlled by White alone."
	other = _inspect(fen, "square", "d5", "black")
	assert "Legal accessibility is unavailable for Black" in other.summary
	assert "White to move" in other.summary
