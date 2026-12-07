from io import StringIO

import chess.pgn
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import (
	BoardState,
	InvalidSquareError,
	parse_square,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.move_line import describe_uci_line
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import InvalidPGNError, PGNReview


def test_starting_position_has_twenty_legal_moves_and_white_to_move() -> None:
	state = BoardState()
	assert state.board.fen() == "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
	assert len(state.legal_moves()) == 20
	assert state.side_to_move == "white"


@pytest.mark.parametrize("coordinate", ["a1", "h8", "e4"])
def test_square_coordinates_round_trip(coordinate: str) -> None:
	assert parse_square(coordinate) == {"a1": 0, "e4": 28, "h8": 63}[coordinate]


@pytest.mark.parametrize("coordinate", ["", "a0", "i4", "e44", "E4"])
def test_invalid_square_coordinates_are_rejected(coordinate: str) -> None:
	with pytest.raises(InvalidSquareError):
		parse_square(coordinate)


def test_piece_lookup_names_piece_color_and_empty_square() -> None:
	state = BoardState()
	assert state.describe_square("e1").piece == "white king"
	assert state.describe_square("e4").piece is None


def test_square_order_respects_white_and_black_orientation() -> None:
	state = BoardState()
	assert state.ordered_squares()[0] == "a8"
	assert state.ordered_squares(white_at_bottom=True)[0] == "a8"
	assert state.ordered_squares(white_at_bottom=False)[0] == "h1"


def test_uci_move_converts_to_san_and_updates_position() -> None:
	state = BoardState()
	move = state.push_uci("e2e4")
	assert move.san == "e4"
	assert move.uci == "e2e4"
	assert state.side_to_move == "black"
	assert state.describe_square("e4").piece == "white pawn"
	assert state.parse_san("e5").uci == "e7e5"


def test_san_move_is_applied_and_recorded() -> None:
	state = BoardState()
	move = state.push_san("e4")
	assert move.uci == "e2e4"
	assert move.san == "e4"
	assert state.describe_square("e4").piece == "white pawn"


def test_invalid_san_move_does_not_change_board() -> None:
	state = BoardState()
	before = state.fen
	with pytest.raises(ValueError, match="Invalid or illegal SAN move"):
		state.push_san("Qh9")
	assert state.fen == before


def test_capture_record_names_captured_piece_including_en_passant() -> None:
	state = BoardState()
	state.push_uci("e2e4")
	state.push_uci("d7d5")
	state.push_uci("e4d5")
	assert state.last_move.captured_piece == "black pawn"

	en_passant = BoardState()
	for move in ("e2e4", "a7a6", "e4e5", "d7d5"):
		en_passant.push_uci(move)
	en_passant.push_uci("e5d6")
	assert en_passant.last_move.captured_piece == "black pawn"


def test_invalid_or_illegal_uci_move_does_not_change_board() -> None:
	state = BoardState()
	before = state.fen
	with pytest.raises(ValueError):
		state.push_uci("e2e5")
	assert state.fen == before


def test_null_uci_move_is_not_accepted_as_a_legal_chess_move() -> None:
	state = BoardState()
	with pytest.raises(ValueError):
		state.push_uci("0000")


def test_check_and_checkmate_state_are_reported() -> None:
	check = BoardState("7k/6pp/8/8/8/8/6PP/6K1 b - - 0 1")
	assert check.is_check is False
	mate = BoardState("7k/6Q1/6K1/8/8/8/8/8 b - - 0 1")
	assert mate.is_check is True
	assert mate.is_checkmate is True


def test_pgn_navigation_moves_forward_backward_and_restores_fen() -> None:
	review = PGNReview.from_text('[Event "Test"]\n\n1. e4 e5 2. Nf3 *')
	start_fen = review.fen
	assert review.next_move().san == "e4"
	assert review.next_move().san == "e5"
	assert review.previous_move().san == "e5"
	assert review.fen != start_fen
	assert review.next_move().san == "e5"
	assert review.next_move().san == "Nf3"
	assert review.next_move() is None


def test_pgn_with_no_game_or_parse_errors_is_rejected() -> None:
	with pytest.raises(InvalidPGNError):
		PGNReview.from_text("not a game")


@pytest.mark.parametrize(
	"malformed_pgn",
	[
		"1. e4 blargh *",
		"1. e4 {unfinished comment",
		'[Event "broken"]\n\n$$$$ *',
	],
)
def test_pgn_rejects_silently_ignored_garbage(malformed_pgn: str) -> None:
	with pytest.raises(InvalidPGNError):
		PGNReview.from_text(malformed_pgn)


def test_pgn_reads_custom_initial_fen() -> None:
	pgn = '[SetUp "1"]\n[FEN "4k3/8/8/8/8/8/8/4K3 w - - 0 1"]\n\n1. Kf2 *'
	review = PGNReview.from_text(pgn)
	assert review.initial_fen.startswith("4k3/8/8/8/8/8/8/4K3")
	assert review.next_move().san == "Kf2"


def test_pgn_accepts_move_numbers_attached_to_san() -> None:
	review = PGNReview.from_text("1.e4 e5 2.Nf3 Nc6 *")
	assert [move.san for move in review.move_history] == ["e4", "e5", "Nf3", "Nc6"]


def test_pgn_reader_does_not_mutate_input_stream() -> None:
	stream = StringIO('[Event "Test"]\n\n1. d4 *')
	assert PGNReview.from_stream(stream).next_move().san == "d4"


@pytest.mark.parametrize(
	("fen", "uci", "moving_piece", "changed_squares"),
	[
		("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "e2e4", "white pawn", ("e2", "e4")),
		("4k3/8/8/8/8/8/4r3/4K3 w - - 0 1", "e1e2", "white king", ("e1", "e2")),
		("4k3/8/8/8/8/8/8/4K2R w K - 0 1", "e1g1", "white king", ("e1", "f1", "g1", "h1")),
		("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "e5d6", "white pawn", ("d5", "d6", "e5")),
		("4k3/P7/8/8/8/8/8/4K3 w - - 0 1", "a7a8q", "white pawn", ("a7", "a8")),
		("4k3/P7/8/8/8/8/8/4K3 w - - 0 1", "a7a8r", "white pawn", ("a7", "a8")),
		("4k3/P7/8/8/8/8/8/4K3 w - - 0 1", "a7a8b", "white pawn", ("a7", "a8")),
		("4k3/P7/8/8/8/8/8/4K3 w - - 0 1", "a7a8n", "white pawn", ("a7", "a8")),
	],
)
def test_move_record_contains_moving_piece_and_changed_squares(fen, uci, moving_piece, changed_squares) -> None:
	move = BoardState(fen).push_uci(uci)
	assert move.moving_piece == moving_piece
	assert set(move.changed_squares) == set(changed_squares)


def test_claimable_draws_are_not_reported_as_automatic_game_over() -> None:
	fifty_move_claim = BoardState("r3k3/8/8/8/8/8/8/R3K3 w - - 100 50")
	assert fifty_move_claim.board.can_claim_fifty_moves()
	assert fifty_move_claim.is_game_over is False
	assert fifty_move_claim.game_over_reason is None


def test_single_game_parser_rejects_additional_games() -> None:
	with pytest.raises(InvalidPGNError, match="more than one game"):
		PGNReview.from_text('[Event "First"]\n\n1. e4 *\n\n[Event "Second"]\n\n1. d4 *\n')


def test_review_built_from_a_parsed_game_matches_the_text_entry_point() -> None:
	text = '[Event "Study"]\n\n1. e4 e5 2. Nf3 *'
	from_text = PGNReview.from_text(text)
	from_game = PGNReview.from_game(chess.pgn.read_game(StringIO(text)))

	assert from_game.initial_fen == from_text.initial_fen
	assert from_game.headers == from_text.headers
	assert [record.san for record in from_game.move_history] == [
		record.san for record in from_text.move_history
	]


def test_move_record_carries_number_color_castling_en_passant_and_terminal_state() -> None:
	board = BoardState("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 12")
	castle = board.push_uci("e1g1")
	assert (castle.move_number, castle.color, castle.castling) == (12, "white", "kingside")
	assert (castle.check, castle.checkmate, castle.en_passant) == (False, False, False)

	capture_board = BoardState()
	for uci in ("e2e4", "a7a6", "e4e5", "d7d5"):
		capture_board.push_uci(uci)
	en_passant = capture_board.push_uci("e5d6")
	assert en_passant.en_passant is True
	assert en_passant.captured_piece == "black pawn"

	mate_board = BoardState("7k/P7/6K1/8/8/8/8/8 w - - 0 42")
	promotion = mate_board.push_uci("a7a8q")
	assert promotion.promotion == "queen"
	assert promotion.checkmate is True
	assert promotion.move_number == 42


def test_uci_line_replay_numbers_moves_from_its_own_root() -> None:
	records = describe_uci_line(
		"r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 3 3",
		("a7a6", "f1b5"),
	)
	assert [(record.move_number, record.color) for record in records] == [(3, "black"), (4, "white")]


def test_uci_line_replay_rejects_an_illegal_move_by_name() -> None:
	with pytest.raises(ValueError, match="e2e5"):
		describe_uci_line(chess.STARTING_FEN, ("e2e5",))

