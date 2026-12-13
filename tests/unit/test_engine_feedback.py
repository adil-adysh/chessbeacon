from pathlib import PurePosixPath

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	EngineCapabilities,
	EngineOptions,
	ExplorationBudgets,
	ExplorationDecision,
	ExplorationLineResult,
	ExplorationResult,
	Variation,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation import engine_feedback
from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
	EngineFeedbackPresenter,
	describe_best_move,
	describe_engine_error,
	describe_engine_settings,
	describe_exploration_line,
	describe_exploration_request,
	describe_exploration_summary,
	describe_feedback_error,
	describe_line_boundary,
	describe_line_details,
	format_evaluation,
	format_variation,
	variation_by_rank,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.move_speech import Verbosity

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
BLACK_ROOT = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 3 3"
LATE_ROOT = "4k3/8/8/8/8/8/8/4K2R w - - 0 25"
CASTLING_ROOT = "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 12"
PROMOTION_ROOT = "7k/P7/6K1/8/8/8/8/8 w - - 0 42"


def _variation(rank: int, uci: tuple[str, ...], san: tuple[str, ...], score: int | None = 40, depth=18) -> Variation:
	return Variation(rank, score, None, uci, san, depth)


def test_engine_line_from_a_black_to_move_root_names_black_and_keeps_numbering() -> None:
	variation = _variation(1, ("a7a6", "f1b5"), ("a6", "Bb5"))
	assert format_variation(variation, BLACK_ROOT, "standard") == (
		"First choice: Black pawn a6. White is slightly better."
	)
	assert "Suggested line: Black pawn from a7 to a6. White bishop from f1 to b5." in format_variation(
		variation, BLACK_ROOT, "detailed"
	)


def test_engine_line_starting_at_move_twenty_five_keeps_its_number() -> None:
	variation = _variation(2, ("h1h2",), ("Rh2",))
	text = format_variation(variation, LATE_ROOT, "detailed")
	assert text.startswith("Second choice: White rook from h1 to h2.")
	assert "Move 25" in text or "Suggested line: White rook from h1 to h2." in text


def test_engine_line_describes_castling_and_promotion_from_the_root() -> None:
	castling = _variation(1, ("e1g1",), ("O-O",))
	assert format_variation(castling, CASTLING_ROOT, "advanced").startswith("White O-O")
	promotion = _variation(1, ("a7a8q",), ("a8=Q#",))
	assert format_variation(promotion, PROMOTION_ROOT, "minimal").startswith(
		"White a8=Q#"
	)


def test_minimal_and_standard_speech_keep_color_and_drop_engine_jargon() -> None:
	variation = _variation(1, ("g1f3",), ("Nf3",))
	assert format_variation(variation, START, "minimal") == (
		"White Nf3, White is slightly better."
	)
	assert format_variation(variation, START) == (
		"First choice: White knight f3. White is slightly better."
	)


def test_detailed_speech_names_the_suggested_line_and_depth() -> None:
	variation = _variation(2, ("d2d4", "d7d5"), ("d4", "d5"), score=-20, depth=16)
	assert format_variation(variation, START, "detailed") == (
		"Second choice: White pawn from d2 to d4. Black is slightly better. "
		"Suggested line: White pawn from d2 to d4. Black pawn from d7 to d5. Depth 16."
	)


def test_best_move_uses_the_same_choice_language() -> None:
	variation = _variation(1, ("g1f3",), ("Nf3",))
	assert describe_best_move(variation, START) == format_variation(variation, START)


def test_candidate_summary_names_rank_move_and_evaluation_without_a_line() -> None:
	presenter = EngineFeedbackPresenter()
	variation = _variation(2, ("e2e4", "e7e5"), ("e4", "e5"), score=30)
	text = presenter.candidate_summary(variation, START)

	assert text == "Second choice: White pawn e4. White is slightly better, about 0.3 pawns."
	assert "Suggested line" not in text


def test_best_move_only_omits_evaluation_and_continuation_even_in_beginner_mode() -> None:
	presenter = EngineFeedbackPresenter(lambda: "beginner")
	variation = _variation(1, ("e2e4", "e7e5"), ("e4", "e5"), score=30)

	text = presenter.best_move_only(variation, START)
	assert text == "Best move: White pawn from e2 to e4."
	assert "better" not in text
	assert "Suggested line" not in text


def test_candidate_lookup_returns_requested_rank_without_reordering_engine_lines() -> None:
	variations = (
		_variation(1, ("g1f3",), ("Nf3",)),
		_variation(2, ("d2d4",), ("d4",), score=-20, depth=16),
	)
	assert variation_by_rank(variations, 2) is variations[1]
	assert variation_by_rank(variations, 3) is None


def test_evaluation_uses_advantage_bands_and_friendly_units() -> None:
	assert format_evaluation(_variation(1, ("g1f3",), ("Nf3",), score=40)) == "White is slightly better."
	assert format_evaluation(_variation(1, ("g1f3",), ("Nf3",), score=90)) == "White has a small advantage."
	assert format_evaluation(_variation(1, ("g1f3",), ("Nf3",), score=0)) == "The position is equal."
	assert format_evaluation(_variation(1, ("g1f3",), ("Nf3",), score=-20)) == "Black is slightly better."
	assert format_evaluation(_variation(1, ("g1f3",), ("Nf3",), score=40), explicit=True) == (
		"White is slightly better, about half a pawn."
	)
	assert format_evaluation(_variation(1, ("g1f3",), ("Nf3",), score=None)) == "The evaluation is unavailable."


def test_mate_is_announced_without_converting_to_pawns() -> None:
	variation = Variation(1, None, 3, ("g1f3",), ("Nf3",), 12)
	assert format_variation(variation, START) == "First choice: White knight f3. White mates in 3."
	black_mate = Variation(1, None, -2, ("g1f3",), ("Nf3",), 12)
	assert format_evaluation(black_mate) == "Black mates in 2."


def test_unreplayable_engine_line_falls_back_to_san_with_the_root_color() -> None:
	variation = _variation(1, ("badmove",), ("Nf3",))
	text = format_variation(variation, START)
	assert text.startswith("First choice: White knight f3.")
	assert "badmove" not in text


def test_exploration_request_and_summary_avoid_ply_and_rank_terms() -> None:
	assert describe_exploration_request((2, 1), 4) == (
		"Looking 2 moves ahead for the second choice, then the first choice."
	)
	assert describe_exploration_request((), 8, line_count=4) == "Calculating up to 4 engine lines, looking 4 moves ahead."
	assert describe_exploration_request((1,), 4, continued_from_ply=6) == (
		"Looking 2 moves ahead for the first choice. Continuing from move 6 of the current line."
	)


def test_exploration_summary_reports_ready_or_partial_lines_without_jargon() -> None:
	complete = ExplorationResult(
		"job", "source", (_exploration_line(),), 4, True, requested_count=3, available_count=1
	)
	assert describe_exploration_summary(complete) == "Found 1 of the 3 requested lines."
	partial = ExplorationResult("job", "source", (_exploration_line(complete=False),), 4, True)
	assert describe_exploration_summary(partial).startswith("Found part of the requested line.")
	stage = ExplorationResult("job", "source", (), 4, False, error="stage_timeout")
	assert describe_exploration_summary(stage) == "The engine could not finish calculating this line."
	overall = ExplorationResult("job", "source", (), 4, False, error="overall_timeout")
	assert describe_exploration_summary(overall) == (
		"The engine took too long. Try fewer lines or a shorter continuation."
	)


def test_exploration_line_and_details_describe_moves_not_plies() -> None:
	line = _exploration_line()
	assert describe_exploration_line(line, START).startswith("First choice: White knight f3.")
	details = describe_line_details(line, START)
	assert details.startswith("Move 1 of this line: White knight f3.")
	assert "Ply" not in details
	assert "cached" not in details
	assert details.endswith("End of the suggested line. First choice: White knight f3. "
		"White is slightly better.")


def test_engine_errors_are_translated_to_short_user_messages() -> None:
	assert describe_engine_error("engine_error") == "The chess engine stopped unexpectedly."
	assert describe_engine_error("invalid_configuration") == "Check the engine path and analysis settings."
	assert describe_engine_error("stage_timeout") == "The engine could not finish calculating this line."
	assert describe_engine_error("permission_denied") == "Engine analysis is not allowed in this game."
	assert describe_engine_error("unknown_internal_error") == (
		"Engine analysis failed. Check the engine configuration and try again."
	)


def test_feedback_error_keeps_user_messages_and_hides_internals() -> None:
	assert describe_feedback_error(ValueError("Enter Analyze mode first.")) == "Enter Analyze mode first."
	assert describe_feedback_error(FileNotFoundError("C:\\secret\\path.pgn")) == "A file operation failed."
	assert describe_feedback_error(RuntimeError("internal detail")) == (
		"Something went wrong. See the NVDA log for details."
	)


def _exploration_line(*, complete: bool = True) -> ExplorationLineResult:
	variation = _variation(1, ("g1f3",), ("Nf3",))
	return ExplorationLineResult(
		rank_path=(1,),
		uci_moves=("g1f3",),
		san_moves=("Nf3",),
		final_fen=START,
		score_cp=40,
		mate=None,
		depth=18,
		stage_depths=(18,),
		elapsed_ms=10,
		settings=None,
		complete=complete,
		decisions=(ExplorationDecision(1, START, variation, cache_hit=True),),
	)

def test_presenter_reads_verbosity_at_announcement_time() -> None:
	current = [Verbosity.MINIMAL]
	presenter = EngineFeedbackPresenter(lambda: current[0])
	variation = _variation(1, ("g1f3",), ("Nf3",))

	minimal = presenter.variation(variation, START)
	current[0] = Verbosity.DETAILED
	detailed = presenter.variation(variation, START)

	assert minimal != detailed
	assert "Suggested line" in detailed
	assert "Depth" in detailed


def test_settings_summary_states_limits_unsupported_options_and_prefetch_state() -> None:
	options = EngineOptions(
		path="C:\\engines\\stockfish.exe",
		threads=8,
		hash_mb=512,
		multipv=3,
		time_limit=5,
		depth_limit=25,
		node_limit=1_000_000,
		pv_length=12,
		verbosity="detailed",
		prefetch=True,
	)
	capabilities = EngineCapabilities(
		advertised_options=frozenset({"Hash", "MultiPV"}),
		unsupported_requested=frozenset({"Threads"}),
		multipv_supported=True,
	)

	text = describe_engine_settings(
		options,
		capabilities,
		ExplorationBudgets(per_stage_seconds=5, overall_seconds=60),
	)

	assert "stockfish.exe" in text
	assert "C:\\engines" not in text
	assert "does not support changing the number of threads" in text
	assert "Depth 25 and 1,000,000 nodes" in text
	assert "time limit is not sent" in text
	assert "Line exploration: 5 seconds per calculation and 60 seconds in total" in text
	assert "Prefetch is enabled but inactive because a depth limit" in text
	assert "Speech verbosity: detailed" in text


def test_windows_engine_filename_is_readable_on_posix_path_semantics(monkeypatch) -> None:
	monkeypatch.setattr(engine_feedback, "Path", PurePosixPath)
	text = engine_feedback.describe_engine_settings(EngineOptions(path=r"C:\engines\stockfish.exe"))

	assert "Engine: stockfish.exe." in text
	assert r"C:\engines" not in text


def test_settings_summary_explains_unavailable_capabilities() -> None:
	text = describe_engine_settings(EngineOptions(threads=2))

	assert "2 threads" in text
	assert "capability checks are unavailable until the engine starts" in text
	assert "Prefetch is disabled" in text


def test_line_boundary_names_the_resulting_position_and_side_to_move() -> None:
	assert describe_line_boundary("start", "white") == (
		"Starting position of the suggested line. White to move."
	)
	assert describe_line_boundary("end", "black") == "End of the suggested line. Black to move."


def test_line_boundary_rejects_unknown_edges_and_colors() -> None:
	with pytest.raises(ValueError):
		describe_line_boundary("middle", "white")
	with pytest.raises(ValueError):
		describe_line_boundary("start", "green")
