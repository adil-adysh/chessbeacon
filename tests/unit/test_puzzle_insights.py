from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.presentation.puzzle_insights import (
	format_puzzle_insights,
	format_puzzle_storm_dashboard,
)


def test_formats_official_dashboard_and_recent_activity_without_inventing_values() -> None:
	text = format_puzzle_insights(
		{
			"days": 30,
			"global": {"nb": 10, "firstWins": 7, "puzzleRatingAvg": 1512},
			"themes": {"fork": {"theme": "Fork", "results": {"performance": 1530}}},
		},
		[{"win": False, "puzzle": {"id": "abc"}}],
	)
	assert "Last 30 days. 10 attempts. 7 solved on the first try." in text
	assert "70 percent" in text
	assert "Average puzzle rating: 1512." in text
	assert "Fork" not in text
	assert "abc, not solved" in text


def test_missing_or_empty_stats_are_reported_as_missing() -> None:
	assert "did not provide dashboard totals" in format_puzzle_insights({}, [])
	assert "No recent puzzle activity" in format_puzzle_insights({}, [])
	assert "No older activity page entries" in format_puzzle_insights({}, [], activity_page_label="Older activity page")


def test_older_page_summary_does_not_call_it_the_most_recent_activity() -> None:
	text = format_puzzle_insights(
		{"days": 30, "global": {"nb": 0, "firstWins": 0}},
		[{"win": True, "puzzle": {"id": "older"}}],
		activity_page_label="Older activity page",
	)
	assert "Older activity page entries loaded: 1." in text
	assert "First puzzle on this page: older, solved." in text
	assert "Most recent puzzle" not in text


def test_selected_theme_reports_official_attempt_accuracy_and_performance() -> None:
	text = format_puzzle_insights(
		{
			"days": 90,
			"global": {"nb": 20, "firstWins": 15},
			"themes": {
				"fork": {"theme": "Fork", "results": {"nb": 6, "firstWins": 4, "performance": 1472}},
				"mateIn1": {"theme": "Mate in 1", "results": {"nb": 9, "firstWins": 8, "performance": 1620}},
			},
		},
		[],
		selected_theme="fork",
	)

	assert "Fork. 6 attempts. 4 solved on the first try. First-try accuracy 67 percent." in text
	assert "Lichess-reported performance 1472." in text
	assert "strongest themes: Mate in 1, Fork" in text
	assert "Themes to review: Fork, Mate in 1" in text


def test_theme_comparisons_require_five_attempts_and_ignore_invalid_rows() -> None:
	text = format_puzzle_insights(
		{
			"themes": {
				"fork": {"theme": "Fork", "results": {"nb": 4, "firstWins": 2, "performance": 1500}},
				"pin": {"theme": "Pin", "results": {"nb": 8, "firstWins": 4, "performance": True}},
				"skewer": {"theme": "Skewer", "results": {"nb": 9, "firstWins": 10, "performance": 1400}},
			},
		},
		[],
		selected_theme="fork",
	)

	assert "Fewer than five attempts" in text
	assert "not enough data for comparisons" in text
	assert "strongest themes" not in text


def test_dashboard_rejects_boolean_numeric_values() -> None:
	text = format_puzzle_insights(
		{"days": True, "global": {"nb": True, "firstWins": False, "puzzleRatingAvg": True}},
		[],
	)

	assert "Puzzle performance. Lichess did not provide attempt totals." in text
	assert "Average puzzle rating" not in text


def test_storm_insights_uses_official_highscores_and_daily_aggregates() -> None:
	text = format_puzzle_storm_dashboard(
		"alice",
		{
			"high": {"day": 8, "week": 12, "month": 17, "allTime": 33},
			"days": [
				{"_id": "2026/12/12", "score": 17, "runs": 2},
				{"_id": "2026/12/11", "score": 8, "runs": 1},
			],
		},
	)

	assert "Puzzle Storm statistics for alice." in text
	assert "8 today, 12 this week, 17 this month, 33 all time" in text
	assert "Daily history entries: 2. Runs recorded: 3." in text
	assert "Best score in returned history: 17 on 2026/12/12." in text


def test_storm_insights_does_not_fabricate_missing_highscores() -> None:
	text = format_puzzle_storm_dashboard("alice", {"high": {}, "days": []})

	assert "did not provide high scores" in text
	assert "No daily history entries were returned" in text


def test_storm_insights_ignores_malformed_daily_rows_and_negative_scores() -> None:
	text = format_puzzle_storm_dashboard(
		"alice",
		{
			"high": {"day": True, "week": 2},
			"days": [
				{"_id": "2026/12/12", "score": 12, "runs": 2},
				{"_id": "invalid", "score": -1, "runs": 4},
				{"score": 8, "runs": "3"},
				None,
			],
		},
	)

	assert "High scores: 2 this week." in text
	assert "Daily history entries: 1. Runs recorded: 2." in text
	assert "Best score in returned history: 12 on 2026/12/12." in text


def test_storm_insights_does_not_report_zeroes_for_invalid_daily_rows() -> None:
	text = format_puzzle_storm_dashboard("alice", {"high": {}, "days": [{"score": -1, "runs": 2}]})

	assert "did not provide valid daily history entries" in text
	assert "Runs recorded: 0" not in text
