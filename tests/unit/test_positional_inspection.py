import re

import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.inspection_spec import (
	InspectionResult,
	build_inspection_query,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.position_facts import (
	ControllerInfo,
	FileStatus,
	PositionFacts,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.inspection import (
	describe_inspection,
	inspect_position,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.inspection_language import (
	compress_squares_by_rank,
	format_control_status,
	format_count,
	format_empty_result,
	format_piece,
	format_relationship,
	format_square_set,
	format_unavailable,
)


class _CountingBoard(chess.Board):
	def __init__(self, fen: str = chess.STARTING_FEN):
		super().__init__(fen)
		self.legal_moves_calls = 0

	@property
	def legal_moves(self):
		self.legal_moves_calls += 1
		return super().legal_moves


def _expand_compressed_squares(text: str) -> set[chess.Square]:
	if text == "No squares":
		return set()
	squares: set[chess.Square] = set()
	for chunk in text.split(". "):
		match = re.fullmatch(r"Rank ([1-8]): (.+)", chunk.strip())
		assert match, f"Unexpected rank chunk: {chunk!r}"
		for item in match.group(2).split(", "):
			if " through " in item:
				start_name, end_name = item.split(" through ")
				start_sq = chess.parse_square(start_name)
				end_sq = chess.parse_square(end_name)
				rank_idx = chess.square_rank(start_sq)
				assert chess.square_rank(end_sq) == rank_idx
				for file_idx in range(chess.square_file(start_sq), chess.square_file(end_sq) + 1):
					squares.add(chess.square(file_idx, rank_idx))
			else:
				squares.add(chess.parse_square(item))
	return squares


def test_inspection_language_compression_and_primitives():
	assert compress_squares_by_rank(()) == "No squares"
	sample = (
		chess.H1,
		chess.A1,
		chess.C1,
		chess.D1,
		chess.E1,
		chess.B2,
		chess.C1,
	)
	compressed = compress_squares_by_rank(sample)
	assert compressed == "Rank 1: a1, c1 through e1, h1. Rank 2: b2"
	assert _expand_compressed_squares(compressed) == set(sample)

	assert format_square_set((), empty_text="none") == "none"
	assert format_square_set((chess.E4, chess.D4), compress_above=8) == "d4, e4"
	assert format_count(1, "square") == "1 square"
	assert format_count(4, "square") == "4 squares"
	assert format_piece(chess.C3, chess.Piece(chess.KNIGHT, chess.WHITE)) == "White knight on c3"
	assert format_control_status(0, 0) == "uncontrolled"
	assert format_control_status(2, 0) == "controlled only by White"
	assert format_control_status(0, 1) == "controlled only by Black"
	assert format_control_status(1, 1) == "contested"

	actors = (
		ControllerInfo(chess.F6, chess.Piece(chess.KNIGHT, chess.BLACK), False),
		ControllerInfo(chess.E6, chess.Piece(chess.BISHOP, chess.BLACK), True),
	)
	assert format_relationship("Attacked by", actors) == (
		"Attacked by Black knight on f6 and Black bishop on e6 (pinned)"
	)
	assert "unavailable" in format_unavailable("Black's legal mobility", "white to move")
	assert format_empty_result("No vulnerable pieces.") == "No vulnerable pieces."


@pytest.mark.parametrize(
	("fen", "capture"),
	[
		("4k3/8/2p5/3p4/4P3/8/8/4K3 w - - 0 1", "exd5"),
		("4k3/2p5/8/3pP3/8/8/8/4K3 w - d6 0 1", "exd6"),
	],
)
def test_threats_reports_legal_recapture_after_capture_and_en_passant(fen, capture):
	speech = describe_inspection(fen, "threats", ("d5",))
	assert "Black pawn on d5." in speech
	assert f"Legal captures against it: {capture}." in speech
	assert f"After {capture}, legal recaptures: cx{capture[-2:]}." in speech


def test_threats_distinguishes_geometric_attack_and_illegal_pinned_capture():
	fen = "k3r3/8/8/3p4/4P3/8/8/4K3 w - - 0 1"
	speech = describe_inspection(fen, "threats", ("d5",))
	assert "Black pawn on d5." in speech
	assert "Attacked by White pawn on e4 (pinned)." in speech
	assert "Undefended." in speech
	assert "Legal captures against it: none for the side to move." in speech


def test_threats_reports_explicit_attacker_and_defender_identities():
	fen = "4k3/8/2p1b3/3p4/4P3/2N5/8/4K3 w - - 0 1"
	speech = describe_inspection(fen, "threats", ("d5",))
	assert "Attacked by White knight on c3 and White pawn on e4." in speech
	assert "Defended by Black pawn on c6 and Black bishop on e6." in speech


def test_threats_on_side_to_move_piece_reports_real_turn():
	speech = describe_inspection("4k3/8/8/3p4/4P3/8/8/4K3 w - - 0 1", "threats", ("e4",))
	assert "No immediate legal captures (white to move)." in speech


def test_pinned_piece_keeps_geometric_control_while_losing_illegal_mobility():
	fen = "k3r3/8/8/3p4/4P3/8/8/4K3 w - - 0 1"
	mobility = describe_inspection(fen, "mobility", ("e4",))
	assert "White pawn on e4" in mobility
	assert "Pinned." in mobility
	assert "d5" in mobility
	assert "exd5" not in mobility


def test_mobility_compresses_large_geometric_attacks_and_explains_unavailability():
	fen = "4k3/8/8/8/3Q4/8/8/4K3 w - - 0 1"
	white_q = describe_inspection(fen, "mobility", ("d4",))
	assert "White queen on d4." in white_q
	assert "Geometric attacks (27):" in white_q
	assert "Rank 4:" in white_q

	black_k = describe_inspection(fen, "mobility", ("e8",))
	assert "Black's legal mobility is unavailable (white to move)." in black_k


def test_pawn_pushes_appear_in_mobility_while_geometric_attacks_are_diagonal():
	speech = describe_inspection(chess.STARTING_FEN, "mobility", ("e2",))
	assert "2 legal moves: e3, e4." in speech
	assert "d3, f3" in speech


def test_promotion_choices_appear_in_mobility_and_threats():
	fen = "1n5k/P7/8/8/8/8/8/7K w - - 0 1"
	mobility = describe_inspection(fen, "mobility", ("a7",))
	for move in ("a8=Q", "a8=R", "a8=B", "a8=N", "axb8=Q", "axb8=R", "axb8=B", "axb8=N"):
		assert move in mobility
	threats = describe_inspection(fen, "threats", ("b8",))
	for move in ("axb8=Q", "axb8=R", "axb8=B", "axb8=N"):
		assert move in threats


def test_en_passant_appears_in_pawn_mobility():
	fen = "4k3/2p5/8/3pP3/8/8/8/4K3 w - d6 0 1"
	mobility = describe_inspection(fen, "mobility", ("e5",))
	assert "exd6" in mobility
	assert "e6" in mobility


def test_value_and_compare_include_identities_attackers_defenders_and_differences():
	fen = "4k3/8/8/3n4/4P3/2N5/8/4K3 w - - 0 1"
	val_d5 = describe_inspection(fen, "value", ("d5",))
	assert "Black knight on d5" in val_d5
	assert "3 material points" in val_d5
	assert "Black's legal mobility is unavailable (white to move)" in val_d5
	assert "attacked by White knight on c3 and White pawn on e4" in val_d5
	assert "undefended" in val_d5

	compared = describe_inspection(fen, "compare", ("e4", "d5"))
	assert "White pawn on e4" in compared
	assert "Black knight on d5" in compared
	assert "Black knight on d5 has 2 more material points than White pawn on e4 (3 vs 1)." in compared
	assert "Black knight on d5 geometrically attacks 6 more squares (8 vs 2)." in compared
	assert "Black knight on d5 is attacked and undefended while White pawn on e4 is not." in compared


def test_pieces_and_weakpieces_report_identities_and_reasons():
	fen = "4k3/8/8/3n4/4P3/2N5/8/4K3 w - - 0 1"
	pieces = describe_inspection(fen, "pieces", ())
	assert "3 white pieces, 2 black pieces." in pieces
	assert "king on e1" in pieces
	assert "knight on c3" in pieces
	assert "pawn on e4" in pieces
	assert "knight on d5" in pieces
	assert "king on e8" in pieces
	assert "2 attacked and undefended (White knight on c3, Black knight on d5)" in pieces

	weak = describe_inspection(fen, "weakpieces", ())
	assert "Black knight on d5" in weak
	assert "attacked by White knight on c3 and White pawn on e4, undefended" in weak
	assert "White knight on c3 (attacked by Black knight on d5, undefended)" in weak
	assert "White pawn on e4 (" not in weak

	# Pinned but defended piece still appears in weakpieces with reason, and calm position avoids bare "None".
	pinned_fen = "4k3/8/8/8/4r3/4N3/3P4/4K3 w - - 0 1"
	pinned_weak = describe_inspection(pinned_fen, "weakpieces", ())
	assert "White knight on e3" in pinned_weak
	assert "pinned" in pinned_weak

	calm_weak = describe_inspection("4k3/8/8/8/8/8/8/4K3 w - - 0 1", "weakpieces", ())
	assert "No vulnerable pieces" in calm_weak


def test_position_facts_generates_legal_moves_at_most_once_and_preserves_board():
	board = _CountingBoard("4k3/2p5/8/3pP3/4N3/8/8/4K3 w - d6 0 1")
	before_fen = board.fen()
	facts = PositionFacts(board)
	assert board.legal_moves_calls == 0

	facts.square_control(chess.D6)
	facts.uncontrolled_squares(None)
	facts.files_overview()
	facts.inspect_file("e")
	facts.inspect_rank(5)
	facts.inspect_diagonal(chess.D5)
	facts.all_piece_activities(include_legal_moves=False)
	assert facts._legal_moves is None

	facts.square_access(chess.D6)
	facts.piece_activity(chess.E4, include_legal_moves=True)
	facts.piece_activity(chess.E5, include_legal_moves=True)
	assert facts._legal_moves is not None
	assert board.legal_moves_calls == 0
	assert board.fen() == before_fen

	diff = facts.whatif("exd6")
	assert diff.move.en_passant is True
	assert facts.fen == before_fen
	assert board.fen() == before_fen


def test_control_reports_classification_symmetry_and_excludes_pawn_pushes():
	fen = "k3r3/8/8/3p4/4P3/8/8/4K3 w - - 0 1"
	control_d5 = inspect_position(fen, "control", ("d5",))
	assert isinstance(control_d5, InspectionResult)
	assert "Controlled only by White." in control_d5.summary
	assert "White controllers (1): pawn on e4 (pinned)." in control_d5.summary
	assert "Black has no controllers." in control_d5.summary
	assert control_d5.details is not None
	assert "pinned" in control_d5.details

	control_e3 = inspect_position(chess.STARTING_FEN, "control", ("e3",))
	assert "pawn on e2" not in control_e3.summary
	assert "pawn on d2" in control_e3.summary and "pawn on f2" in control_e3.summary

	control_e5 = inspect_position(chess.STARTING_FEN, "control", ("e5",))
	assert "Uncontrolled." in control_e5.summary


def test_access_covers_pawn_pushes_promotion_en_passant_and_pins():
	pushes = inspect_position(chess.STARTING_FEN, "access", ("e4",))
	assert "1 legal move to 1 destination (e4): e4." in pushes.summary

	promotion = inspect_position("7k/P7/8/8/8/8/8/7K w - - 0 1", "access", ("a8",))
	for move in ("a8=Q", "a8=R", "a8=B", "a8=N"):
		assert move in promotion.summary

	ep = inspect_position("4k3/2p5/8/3pP3/8/8/8/4K3 w - d6 0 1", "access", ("d6",))
	assert "exd6" in ep.summary
	assert "Includes en passant." in ep.summary

	pinned = inspect_position("k3r3/8/8/3p4/4P3/8/8/4K3 w - - 0 1", "access", ("d5",))
	assert "No legal moves for white to d5 (0 destinations)." in pinned.summary
	assert "Restricted white geometric attackers: pawn on e4 (pinned)." in pinned.summary
	assert "not black's turn" in (pinned.details or "")


def test_uncontrolled_supports_both_color_filters_compression_and_explicit_viewer_only():
	none_side = inspect_position(chess.STARTING_FEN, "uncontrolled", ())
	white_only = inspect_position(chess.STARTING_FEN, "uncontrolled", ("white",))
	black_only = inspect_position(chess.STARTING_FEN, "uncontrolled", ("black",))

	assert none_side.open_viewer is False
	assert white_only.open_viewer is False
	assert black_only.open_viewer is False
	assert "20 squares uncontrolled by either side." in none_side.summary
	assert "42 squares uncontrolled by white." in white_only.summary
	assert "42 squares uncontrolled by black." in black_only.summary
	assert "Rank 8: a8 through h8" in white_only.summary
	assert "Rank 1: a1 through h1" in black_only.summary
	assert "Rank 8:" in (white_only.details or "")
	assert "Rank 1:" in (black_only.details or "")

	# Round-trip expandability of compressed square summary.
	facts = PositionFacts.from_fen(chess.STARTING_FEN)
	expected_white_uncontrolled = set(facts.uncontrolled_squares(chess.WHITE).squares)
	compressed_part = white_only.summary.split("42 squares uncontrolled by white. ")[1].rstrip(".")
	assert _expand_compressed_squares(compressed_part) == expected_white_uncontrolled

	explicit_details = inspect_position(
		chess.STARTING_FEN,
		build_inspection_query("uncontrolled", ("white",), details=True),
	)
	assert explicit_details.open_viewer is True


def test_files_file_rank_and_diagonal_report_occupancy_control_rays_and_movement():
	fen = "r3k2r/pp1p1ppp/8/8/2B1P3/8/PP3PPP/R2QK2R w KQkq - 0 1"
	files_res = inspect_position(fen, "files", ())
	assert "Open files: c." in files_res.summary
	assert "Half-open for white: d." in files_res.summary
	assert "Half-open for black: e." in files_res.summary
	assert "file c: White bishop on c4" in files_res.summary
	assert "file d: White queen on d1, Black pawn on d7" in files_res.summary
	assert "file e: White king on e1, White pawn on e4, Black king on e8" in files_res.summary

	facts = PositionFacts.from_fen(fen)
	assert facts.inspect_file("c").file_status is FileStatus.OPEN
	assert facts.inspect_file("d").file_status is FileStatus.HALF_OPEN_WHITE
	assert facts.inspect_file("e").file_status is FileStatus.HALF_OPEN_BLACK
	assert facts.inspect_file("a").file_status is FileStatus.CLOSED

	file_d = inspect_position(fen, "file", ("d",))
	assert "File d, half-open for white." in file_d.summary
	assert "Control:" in file_d.summary
	assert "blocked at d7 by black pawn" in file_d.summary
	assert "Legal same-file rook/queen moves (white to move):" in file_d.summary

	rank_1 = inspect_position(fen, "rank", ("1",))
	assert "Rank 1." in rank_1.summary
	assert "White rook on a1 toward h1: reaches c1 then blocked at d1 by white queen" in rank_1.summary
	assert "Control:" in rank_1.summary

	diag_c4 = inspect_position(fen, "diagonal", ("c4",))
	assert "c4 (light square), white bishop." in diag_c4.summary
	assert "Diagonal a2-g8" in diag_c4.summary
	assert "Control:" in diag_c4.summary
	assert "blocked at f7 by black pawn" in diag_c4.summary


def test_file_separates_actual_same_file_legal_slider_moves_from_geometric_rays():
	pinned_fen = "4k3/8/8/8/8/8/8/K1R4r w - - 0 1"
	pinned_c = inspect_position(pinned_fen, "file", ("c",))
	assert "Geometric rays: White rook on c1 toward c8: clear through c8." in pinned_c.summary
	assert "Legal same-file rook/queen moves (white to move): none." in pinned_c.summary

	enemy_blocker_fen = "4k3/8/8/8/2p5/8/8/2R1K3 w - - 0 1"
	enemy_c = inspect_position(enemy_blocker_fen, "file", ("c",))
	assert "blocked at c4 by black pawn" in enemy_c.summary
	assert "Legal same-file rook/queen moves (white to move): Rxc4, Rc3, Rc2." in enemy_c.summary

	friendly_blocker_fen = "4k3/8/8/8/2P5/8/8/2R1K3 w - - 0 1"
	friendly_c = inspect_position(friendly_blocker_fen, "file", ("c",))
	assert "blocked at c4 by white pawn" in friendly_c.summary
	assert "Legal same-file rook/queen moves (white to move): Rc3, Rc2." in friendly_c.summary


def test_diagonal_e2_reports_first_blocker_or_edge_from_empty_square_without_sliders():
	fen = "4k3/8/8/8/6p1/3P4/8/4K3 w - - 0 1"
	diag_e2 = inspect_position(fen, "diagonal", ("e2",))
	assert "e2 (light square), empty." in diag_e2.summary
	assert "From e2 toward h5: reaches f3 then blocked at g4 by black pawn" in diag_e2.summary
	assert "From e2 toward d1: clear through d1" in diag_e2.summary
	assert "From e2 toward a6: blocked at d3 by white pawn" in diag_e2.summary
	assert "From e2 toward f1: clear through f1" in diag_e2.summary


def test_rank_7_conveys_occupancy_control_partition_and_movement():
	fen = "4k3/pp3ppp/8/8/8/8/1R3PPP/6K1 w - - 0 1"
	rank_7 = inspect_position(fen, "rank", ("7",))
	assert "Rank 7." in rank_7.summary
	assert "Pieces: Black pawn on a7, Black pawn on b7" in rank_7.summary
	assert (
		"Control: controlled only by White (1): b7, "
		"controlled only by Black (3): d7, e7, f7, "
		"uncontrolled (4): a7, c7, g7, h7."
	) in rank_7.summary
	assert "No legal same-rank moves (white to move)." in rank_7.summary
	assert "| white:" in (rank_7.details or "") and "| black:" in (rank_7.details or "")


def test_whatif_preserves_large_control_gains_with_rank_compression_and_no_mutation():
	fen = "4k3/2p2ppp/8/3pP3/8/8/5PPP/3QK3 w - d6 0 1"
	before = chess.Board(fen)
	ep_res = inspect_position(fen, "whatif", ("exd6",))
	assert "If white plays exd6" in ep_res.summary
	assert "File d changes from half-open for white to half-open for black." in ep_res.summary
	assert "File e changes from half-open for black to open." in ep_res.summary
	assert "White queen on d1 gains ray squares d6." in ep_res.summary

	# Queen move that gains > 6 control squares still identifies all gained squares via compression.
	queen_res = inspect_position("4k3/8/8/8/8/8/8/3QK3 w - - 0 1", "whatif", ("Qd4",))
	assert "Rank " in queen_res.summary
	assert "squares." not in queen_res.summary.split("White control gained ")[1].split(".")[0]

	mate_res = inspect_position("6k1/5ppp/8/8/8/8/5PPP/3Q2K1 w - - 0 1", "whatif", ("Qd8+",))
	assert "Checkmate." in mate_res.summary

	check_res = inspect_position("4k3/8/8/8/8/8/4R3/4K3 w - - 0 1", "whatif", ("Re7+",))
	assert "Gives check." in check_res.summary

	countercheck_fen = "4k3/8/8/8/8/8/3Rr3/4K3 w - - 0 1"
	counter_diff = PositionFacts.from_fen(countercheck_fen).whatif("Rxe2+")
	assert counter_diff.check_resolved is True
	assert counter_diff.check_given is True
	counter_res = inspect_position(countercheck_fen, "whatif", ("Rxe2+",))
	assert "Resolves check." in counter_res.summary
	assert "Gives check." in counter_res.summary

	already_exposed_fen = "4k3/8/p7/1N6/3p4/8/8/4K3 w - - 0 1"
	already_exp_diff = PositionFacts.from_fen(already_exposed_fen).whatif("Nc3")
	assert not already_exp_diff.mover_became_exposed
	assert not already_exp_diff.mover_became_undefended

	newly_exposed_fen = "4k3/8/8/3p4/8/2N5/1P6/4K3 w - - 0 1"
	newly_exp_diff = PositionFacts.from_fen(newly_exposed_fen).whatif("Ne4")
	assert [c.square for c in newly_exp_diff.mover_became_undefended] == [chess.E4]
	assert [c.square for c in newly_exp_diff.mover_became_exposed] == [chess.E4]

	pin_res = inspect_position("4k3/8/8/4n3/8/8/8/3R2K1 w - - 0 1", "whatif", ("Re1",))
	assert "Pins created: Black knight on e5." in pin_res.summary

	promo_res = inspect_position("7k/P7/8/8/8/8/8/7K w - - 0 1", "whatif", ("a7a8n",))
	assert "a8=N" in promo_res.summary
	assert "White control gained" in promo_res.summary
	assert before.fen() == fen


def test_color_symmetry_and_explicit_viewer_policy_across_legacy_commands():
	fen = "4k3/8/8/3n4/4P3/2N5/8/4K3 w - - 0 1"
	mirrored = chess.Board(fen).mirror().fen()

	w_ctrl = describe_inspection(fen, "control", ("d5",))
	b_ctrl = describe_inspection(mirrored, "control", ("d4",))
	assert "Controlled only by White." in w_ctrl
	assert "Controlled only by Black." in b_ctrl
	assert "White controllers (2): knight on c3, pawn on e4." in w_ctrl
	assert "Black controllers (2): pawn on e5, knight on c6." in b_ctrl

	w_weak = describe_inspection(fen, "weakpieces", ())
	b_weak = describe_inspection(mirrored, "weakpieces", ())
	assert "Black knight on d5 (attacked by White knight on c3 and White pawn on e4, undefended)" in w_weak
	assert "White knight on d4 (attacked by Black pawn on e5 and Black knight on c6, undefended)" in b_weak

	commands = (
		("value", ("e4",)),
		("compare", ("e4", "d5")),
		("pieces", ()),
		("weakpieces", ()),
		("threats", ("d5",)),
		("mobility", ("c3",)),
		("control", ("d5",)),
		("access", ("d5",)),
		("uncontrolled", ()),
		("uncontrolled", ("white",)),
		("files", ()),
		("file", ("e",)),
		("rank", ("4",)),
		("diagonal", ("e4",)),
		("whatif", ("Nxd5",)),
	)
	for action, args in commands:
		default_res = inspect_position(fen, build_inspection_query(action, args, details=False))
		detail_res = inspect_position(fen, build_inspection_query(action, args, details=True))
		assert default_res.open_viewer is False, action
		assert detail_res.open_viewer is True, action
		assert default_res.summary
		assert detail_res.details
