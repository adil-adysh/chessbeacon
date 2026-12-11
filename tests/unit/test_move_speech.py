from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.presentation.move_speech import (
	Verbosity,
	describe_move,
	describe_san,
	describe_uci_moves,
	format_history_move,
	format_navigation_move,
	move_notation,
)


def _board(moves: tuple[str, ...], fen: str | None = None) -> BoardState:
	board = BoardState(fen)
	for move in moves:
		board.push_uci(move)
	return board


def test_every_verbosity_names_the_moving_color() -> None:
	board = BoardState()
	record = board.push_uci("g1f3")
	assert describe_move(record, Verbosity.BEGINNER) == "White knight from g1 to f3"
	assert describe_move(record, Verbosity.INTERMEDIATE) == "White knight f3"
	assert describe_move(record, Verbosity.ADVANCED) == "White Nf3"


def test_capture_names_the_capturing_square_the_moving_piece_and_the_captured_piece() -> None:
	board = _board(("e2e4", "d7d5"))
	record = board.push_uci("e4d5")
	assert describe_move(record, Verbosity.BEGINNER) == "White pawn from e4 captures the black pawn on d5"
	assert describe_move(record, Verbosity.BEGINNER) == "White pawn from e4 captures the black pawn on d5"
	assert describe_move(record, Verbosity.INTERMEDIATE) == "White pawn captures the black pawn on d5"
	assert describe_move(record, Verbosity.ADVANCED) == "White exd5"


def test_two_pawns_that_can_capture_the_same_square_are_distinguished_by_origin() -> None:
	position = "4k3/8/8/2p1p3/3P4/8/8/4K3 b - - 0 1"
	left = BoardState(position).push_uci("c5d4")
	right = BoardState(position).push_uci("e5d4")
	assert left.san == "cxd4" and right.san == "exd4"
	assert describe_move(left, Verbosity.BEGINNER) == "Black pawn from c5 captures the white pawn on d4"
	assert describe_move(right, Verbosity.BEGINNER) == "Black pawn from e5 captures the white pawn on d4"


def test_castling_is_named_as_castling_not_a_king_walk() -> None:
	kingside = _board(("e1g1",), "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 12").last_move
	assert describe_move(kingside) == "White castles kingside"
	board = _board(("e1c1",), "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 12")
	queenside = board.last_move
	assert describe_move(queenside) == "White castles queenside"


def test_en_passant_says_so_and_names_the_captured_pawn() -> None:
	board = _board(("e2e4", "a7a6", "e4e5", "d7d5"))
	record = board.push_uci("e5d6")
	assert record.en_passant is True
	assert describe_move(record, Verbosity.BEGINNER) == "White pawn from e5 captures the black pawn en passant on d6"


def test_promotion_and_check_are_described_once() -> None:
	board = BoardState("7k/P7/6K1/8/8/8/8/8 w - - 0 42")
	record = board.push_uci("a7a8q")
	assert record.promotion == "queen"
	assert record.checkmate is True
	text = describe_move(record, Verbosity.BEGINNER)
	assert text == "White pawn from a7 to a8 and becomes a queen, checkmate"
	assert text.count("checkmate") == 1


def test_ambiguous_knight_move_keeps_its_origin_square() -> None:
	board = BoardState("4k3/8/8/8/8/1N6/8/KN3N2 w - - 0 1")
	record = board.push_uci("b1d2")
	assert record.san == "Nb1d2"
	assert describe_move(record, Verbosity.BEGINNER) == "White knight from b1 to d2"
	assert describe_move(record, Verbosity.INTERMEDIATE) == "White knight d2"
	assert describe_move(record, Verbosity.ADVANCED) == "White Nb1d2"


def test_history_move_uses_the_records_own_number_and_color() -> None:
	board = BoardState("7k/8/8/8/8/5n2/8/K7 b - - 0 18")
	record = board.push_uci("f3d4")
	assert format_history_move(record, Verbosity.BEGINNER) == "18. Black knight from f3 to d4."
	assert format_history_move(record, Verbosity.INTERMEDIATE) == "18. Black knight d4."
	assert format_history_move(record, Verbosity.ADVANCED) == "18. Black Nd4."


def test_navigation_speech_uses_numbered_move_without_direction_words() -> None:
	record = BoardState().push_uci("g1f3")

	assert format_navigation_move(record, backward=False) == "1. White knight f3."
	assert format_navigation_move(record, backward=True) == "1. White knight f3."
	assert format_navigation_move(record, backward=True, verbosity=Verbosity.BEGINNER) == "1. White knight from g1 to f3."
	assert format_navigation_move(record, backward=True, verbosity=Verbosity.ADVANCED) == "1. White Nf3."


def test_notation_stays_standard_for_interoperability() -> None:
	board = BoardState()
	assert move_notation(board.push_uci("e2e4")) == "1. e4"
	black = _board(("e2e4", "e7e5")).last_move
	assert move_notation(black) == "1... e5"


def test_san_only_description_still_names_color_castling_and_promotion() -> None:
	assert describe_san("O-O", color="white") == "White castles kingside"
	assert describe_san("O-O-O#", color="black") == "Black castles queenside, checkmate"
	assert describe_san("Nxf7+", color="white") == "White knight captures a piece on f7, check"
	assert describe_san("e8=Q", color="white") == "White pawn e8 and becomes a queen"


def test_uci_line_moves_are_colored_from_their_root() -> None:
	assert describe_uci_moves(
		"r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 3 3",
		("a7a6", "f1b5"),
	) == ("Black pawn a6", "White bishop b5")


def test_captured_piece_unknown_still_reads_as_a_capture() -> None:
	assert describe_san("exd5", color="white") == "White pawn captures a piece on d5"
