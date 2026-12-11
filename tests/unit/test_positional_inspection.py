import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.inspection_spec import InspectionResult
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.position_facts import (
	FileStatus,
	PositionFacts,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.inspection import (
	describe_inspection,
	inspect_position,
)


class _CountingBoard(chess.Board):
	def __init__(self, fen: str = chess.STARTING_FEN):
		super().__init__(fen)
		self.legal_moves_calls = 0

	@property
	def legal_moves(self):
		self.legal_moves_calls += 1
		return super().legal_moves


@pytest.mark.parametrize(
	("fen", "capture"),
	[
		("4k3/8/2p5/3p4/4P3/8/8/4K3 w - - 0 1", "exd5"),
		("4k3/2p5/8/3pP3/8/8/8/4K3 w - d6 0 1", "exd6"),
	],
)
def test_threats_reports_legal_recapture_after_capture_and_en_passant(fen, capture):
	speech = describe_inspection(fen, "threats", ("d5",))
	assert f"Legal captures against it, {capture}." in speech
	assert f"After {capture}, legal recaptures: cx{capture[-2:]}." in speech


def test_threats_distinguishes_geometric_attack_and_illegal_pinned_capture():
	fen = "k3r3/8/8/3p4/4P3/8/8/4K3 w - - 0 1"
	speech = describe_inspection(fen, "threats", ("d5",))
	assert "Attacks from e4." in speech
	assert "Legal captures against it, none for the side to move." in speech
	assert "Pinned geometric attackers: e4." in speech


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


def test_compare_and_pieces_and_weakpieces_report_both_colors():
	fen = "4k3/8/8/3n4/4P3/2N5/8/4K3 w - - 0 1"
	compared = describe_inspection(fen, "compare", ("e4", "d5"))
	assert "White pawn on e4" in compared
	assert "Black knight on d5" in compared
	pieces = describe_inspection(fen, "pieces", ())
	assert "3 white pieces, 2 black pieces." in pieces
	weak = describe_inspection(fen, "weakpieces", ())
	assert "Black knight on d5" in weak
	assert "White pawn on e4" not in weak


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


def test_control_separates_pinned_controllers_and_excludes_pawn_pushes():
	fen = "k3r3/8/8/3p4/4P3/8/8/4K3 w - - 0 1"
	control_d5 = inspect_position(fen, "control", ("d5",))
	assert isinstance(control_d5, InspectionResult)
	assert "White controls (1): pawn on e4 (pinned)." in control_d5.summary
	assert control_d5.details is not None
	assert "pinned" in control_d5.details

	control_e3 = inspect_position(chess.STARTING_FEN, "control", ("e3",))
	assert "pawn on e2" not in control_e3.summary
	assert "pawn on d2" in control_e3.summary and "pawn on f2" in control_e3.summary


def test_access_covers_pawn_pushes_promotion_en_passant_and_pins():
	pushes = inspect_position(chess.STARTING_FEN, "access", ("e4",))
	assert "1 legal move to e4: e4." in pushes.summary

	promotion = inspect_position("7k/P7/8/8/8/8/8/7K w - - 0 1", "access", ("a8",))
	for move in ("a8=Q", "a8=R", "a8=B", "a8=N"):
		assert move in promotion.summary

	ep = inspect_position("4k3/2p5/8/3pP3/8/8/8/4K3 w - d6 0 1", "access", ("d6",))
	assert "exd6" in ep.summary
	assert "Includes en passant." in ep.summary

	pinned = inspect_position("k3r3/8/8/3p4/4P3/8/8/4K3 w - - 0 1", "access", ("d5",))
	assert "No legal moves for white to d5." in pinned.summary
	assert "Restricted white geometric attackers: pawn on e4 (pinned)." in pinned.summary
	assert "turn not flipped" in (pinned.details or "")


def test_uncontrolled_supports_both_color_filters_and_rank_report():
	none_side = inspect_position(chess.STARTING_FEN, "uncontrolled", ())
	white_only = inspect_position(chess.STARTING_FEN, "uncontrolled", ("white",))
	black_only = inspect_position(chess.STARTING_FEN, "uncontrolled", ("black",))

	assert "20 squares uncontrolled by either side." in none_side.summary
	assert "42 squares uncontrolled by white." in white_only.summary
	assert "42 squares uncontrolled by black." in black_only.summary
	assert "Rank 8:" in (white_only.details or "")
	assert "Rank 1:" in (black_only.details or "")


def test_files_file_rank_and_diagonal_report_half_open_and_blocked_rays():
	fen = "r3k2r/pp1p1ppp/8/8/2B1P3/8/PP3PPP/R2QK2R w KQkq - 0 1"
	files_res = inspect_position(fen, "files", ())
	assert "Open files: c." in files_res.summary
	assert "Half-open for white: d." in files_res.summary
	assert "Half-open for black: e." in files_res.summary

	facts = PositionFacts.from_fen(fen)
	assert facts.inspect_file("c").file_status is FileStatus.OPEN
	assert facts.inspect_file("d").file_status is FileStatus.HALF_OPEN_WHITE
	assert facts.inspect_file("e").file_status is FileStatus.HALF_OPEN_BLACK
	assert facts.inspect_file("a").file_status is FileStatus.CLOSED

	file_d = inspect_position(fen, "file", ("d",))
	assert "File d, half-open for white." in file_d.summary
	assert "blocked at d7 by black pawn" in file_d.summary

	rank_1 = inspect_position(fen, "rank", ("1",))
	assert "Rank 1." in rank_1.summary
	assert "White rook on a1 toward h1: reaches c1 then blocked at d1 by white queen" in rank_1.summary
	assert "Control:" in rank_1.summary

	diag_c4 = inspect_position(fen, "diagonal", ("c4",))
	assert "c4 (light square), white bishop." in diag_c4.summary
	assert "Diagonal a2-g8" in diag_c4.summary
	assert "blocked at f7 by black pawn" in diag_c4.summary


def test_file_separates_actual_same_file_legal_slider_moves_from_geometric_rays():
	# Pinned rook on c1 (king on a1, black rook on h1): geometric ray up file c, 0 legal file-c moves.
	pinned_fen = "4k3/8/8/8/8/8/8/K1R4r w - - 0 1"
	pinned_c = inspect_position(pinned_fen, "file", ("c",))
	assert "Geometric rays: White rook on c1 toward c8: clear through c8." in pinned_c.summary
	assert "Legal same-file rook/queen moves (white to move): none." in pinned_c.summary

	# Unpinned rook on c1 blocked at c4 by black pawn vs c3 by white pawn.
	enemy_blocker_fen = "4k3/8/8/8/2p5/8/8/2R1K3 w - - 0 1"
	enemy_c = inspect_position(enemy_blocker_fen, "file", ("c",))
	assert "blocked at c4 by black pawn" in enemy_c.summary
	assert "Legal same-file rook/queen moves (white to move): Rxc4, Rc3, Rc2." in enemy_c.summary

	friendly_blocker_fen = "4k3/8/8/8/2P5/8/8/2R1K3 w - - 0 1"
	friendly_c = inspect_position(friendly_blocker_fen, "file", ("c",))
	assert "blocked at c4 by white pawn" in friendly_c.summary
	assert "Legal same-file rook/queen moves (white to move): Rc3, Rc2." in friendly_c.summary


def test_diagonal_e2_reports_first_blocker_or_edge_from_empty_square_without_sliders():
	# e2 is empty and neither diagonal (a6-f1, d1-h5) has any bishop or queen.
	fen = "4k3/8/8/8/6p1/3P4/8/4K3 w - - 0 1"
	diag_e2 = inspect_position(fen, "diagonal", ("e2",))
	assert "e2 (light square), empty." in diag_e2.summary
	assert "From e2 toward h5: reaches f3 then blocked at g4 by black pawn" in diag_e2.summary
	assert "From e2 toward d1: clear through d1" in diag_e2.summary
	assert "From e2 toward a6: blocked at d3 by white pawn" in diag_e2.summary
	assert "From e2 toward f1: clear through f1" in diag_e2.summary


def test_rank_7_conveys_occupancy_and_control():
	fen = "4k3/pp3ppp/8/8/8/8/1R3PPP/6K1 w - - 0 1"
	rank_7 = inspect_position(fen, "rank", ("7",))
	assert "Rank 7." in rank_7.summary
	assert "a7 black pawn, b7 black pawn" in rank_7.summary
	assert "Control: white controls 1 square (b7), black controls 3 squares (d7, e7, f7)" in rank_7.summary
	assert "uncontrolled (4): a7, c7, g7, h7." in rank_7.summary
	assert "| white:" in (rank_7.details or "") and "| black:" in (rank_7.details or "")


def test_uncontrolled_large_results_request_viewer_with_concise_count():
	large = inspect_position(chess.STARTING_FEN, "uncontrolled", ("white",))
	assert large.open_viewer is True
	assert (large.details or "").startswith("42 squares uncontrolled by white.")

	# Heavily controlled board (<= 12 uncontrolled squares) stays inline.
	small_fen = "4k3/8/2Q5/8/4Q3/3Q4/R6R/4K3 w - - 0 1"
	small = inspect_position(small_fen, "uncontrolled", ())
	assert small.open_viewer is False


def test_whatif_reports_controls_defenses_lines_and_check_without_mutation():
	fen = "4k3/2p2ppp/8/3pP3/8/8/5PPP/3QK3 w - d6 0 1"
	before = chess.Board(fen)
	ep_res = inspect_position(fen, "whatif", ("exd6",))
	assert "If white plays exd6" in ep_res.summary
	assert "File d changes from half-open for white to half-open for black." in ep_res.summary
	assert "File e changes from half-open for black to open." in ep_res.summary
	assert "White queen on d1 gains ray squares d6." in ep_res.summary

	mate_res = inspect_position("6k1/5ppp/8/8/8/8/5PPP/3Q2K1 w - - 0 1", "whatif", ("Qd8+",))
	assert "Checkmate." in mate_res.summary

	check_res = inspect_position("4k3/8/8/8/8/8/4R3/4K3 w - - 0 1", "whatif", ("Re7+",))
	assert "Gives check." in check_res.summary

	# Legal countercheck resolves original check AND gives check.
	countercheck_fen = "4k3/8/8/8/8/8/3Rr3/4K3 w - - 0 1"
	counter_diff = PositionFacts.from_fen(countercheck_fen).whatif("Rxe2+")
	assert counter_diff.check_resolved is True
	assert counter_diff.check_given is True
	counter_res = inspect_position(countercheck_fen, "whatif", ("Rxe2+",))
	assert "Resolves check." in counter_res.summary
	assert "Gives check." in counter_res.summary

	# Moved piece state changes: only report when defended/exposed state actually changed.
	# Knight on b5 is already attacked by a7? Use a6 pawn attacking b5 (undefended), moving to c3 (attacked by d4 pawn, undefended) -> no exposure change!
	already_exposed_fen = "4k3/8/p7/1N6/3p4/8/8/4K3 w - - 0 1"
	already_exp_diff = PositionFacts.from_fen(already_exposed_fen).whatif("Nc3")
	assert not already_exp_diff.mover_became_exposed
	assert not already_exp_diff.mover_became_undefended

	# Defended knight on c3 (defended by b2 pawn) moves to e4 (undefended and attacked by d5 pawn).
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
