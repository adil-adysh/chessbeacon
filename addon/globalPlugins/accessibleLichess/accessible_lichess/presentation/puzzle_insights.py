from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def format_puzzle_insights(
	dashboard: Mapping[str, Any],
	activity: Sequence[Mapping[str, Any]],
	*,
	activity_page_label: str = "Recent activity",
	selected_theme: str | None = None,
) -> str:
	"""Render only figures present in Lichess's official puzzle responses."""
	lines: list[str] = []
	days = dashboard.get("days")
	global_results = dashboard.get("global")
	if isinstance(global_results, Mapping):
		attempts = global_results.get("nb")
		wins = global_results.get("firstWins")
		period = f"Last {days} days" if isinstance(days, int) and not isinstance(days, bool) else "Puzzle performance"
		if (
			isinstance(attempts, int)
			and not isinstance(attempts, bool)
			and isinstance(wins, int)
			and not isinstance(wins, bool)
			and attempts >= 0
			and 0 <= wins <= attempts
		):
			accuracy = (100 * wins / attempts) if attempts else None
			lines.append(f"{period}. {attempts} attempts. {wins} solved on the first try.")
			if accuracy is not None:
				lines.append(f"First-try accuracy {accuracy:.0f} percent.")
		else:
			lines.append(f"{period}. Lichess did not provide attempt totals.")
		rating = global_results.get("puzzleRatingAvg")
		if isinstance(rating, (int, float)) and not isinstance(rating, bool):
			lines.append(f"Average puzzle rating: {rating:g}.")
	else:
		lines.append("Lichess did not provide dashboard totals.")

	themes = dashboard.get("themes")
	if isinstance(themes, Mapping):
		rows: list[tuple[int, int, str, int | float | None]] = []
		for key, value in themes.items():
			if not isinstance(value, Mapping):
				continue
			name = value.get("theme") if isinstance(value.get("theme"), str) else str(key)
			results = value.get("results")
			if not isinstance(results, Mapping):
				continue
			attempts = results.get("nb")
			wins = results.get("firstWins")
			if (
				isinstance(attempts, int)
				and not isinstance(attempts, bool)
				and attempts >= 0
				and isinstance(wins, int)
				and not isinstance(wins, bool)
				and 0 <= wins <= attempts
			):
				performance = results.get("performance")
				if isinstance(performance, bool) or not isinstance(performance, (int, float)):
					performance = None
				rows.append((attempts, wins, name, performance))
		if selected_theme and selected_theme.casefold() != "mix":
			target = _normalize_theme(selected_theme)
			selected = next((row for row in rows if _normalize_theme(row[2]) == target), None)
			if selected is None:
				lines.append(f"No Lichess performance data was returned for {selected_theme} in this period.")
			else:
				attempts, wins, name, performance = selected
				accuracy = 100 * wins / attempts if attempts else None
				detail = f"{name}. {attempts} attempts. {wins} solved on the first try."
				if accuracy is not None:
					detail += f" First-try accuracy {accuracy:.0f} percent."
				if performance is not None:
					detail += f" Lichess-reported performance {performance:g}."
				if attempts < 5:
					detail += " Fewer than five attempts; treat this as a small sample."
				lines.append(detail)
		reliable = [row for row in rows if row[0] >= 5 and row[3] is not None]
		if reliable:
			strongest = ", ".join(row[2] for row in sorted(reliable, key=lambda row: row[3], reverse=True)[:3])
			areas_to_review = ", ".join(row[2] for row in sorted(reliable, key=lambda row: row[3])[:3])
			lines.append(f"Lichess-reported strongest themes: {strongest}. Themes to review: {areas_to_review}.")
		elif rows:
			lines.append("Theme performance has fewer than five attempts per theme, so there is not enough data for comparisons.")
	if activity:
		lines.append(f"{activity_page_label} entries loaded: {len(activity)}.")
		latest = activity[0]
		puzzle = latest.get("puzzle")
		puzzle_id = puzzle.get("id") if isinstance(puzzle, Mapping) else None
		if isinstance(puzzle_id, str):
			outcome = "solved" if latest.get("win") is True else "not solved"
			lines.append(f"First puzzle on this page: {puzzle_id}, {outcome}.")
	else:
		if activity_page_label == "Recent activity":
			lines.append("No recent puzzle activity was returned.")
		else:
			lines.append(f"No {activity_page_label.lower()} entries were returned.")
	return " ".join(lines)


def _normalize_theme(value: str) -> str:
	return "".join(character for character in value.casefold() if character.isalnum())


def format_puzzle_storm_dashboard(username: str, dashboard: Mapping[str, Any]) -> str:
	"""Render only documented Puzzle Storm highscores and daily aggregates."""
	high = dashboard.get("high")
	days = dashboard.get("days")
	if not isinstance(high, Mapping) or not isinstance(days, list):
		return "Lichess returned incomplete Puzzle Storm statistics."
	lines = [f"Puzzle Storm statistics for {username}."]
	labels = (("day", "today"), ("week", "this week"), ("month", "this month"), ("allTime", "all time"))
	values = [
		(f"{value} {label}")
		for key, label in labels
		if isinstance((value := high.get(key)), int) and not isinstance(value, bool) and value >= 0
	]
	if values:
		lines.append("High scores: " + ", ".join(values) + ".")
	else:
		lines.append("Lichess did not provide high scores.")
	recent = [
		row
		for row in days
		if isinstance(row, Mapping)
		and isinstance(row.get("_id"), str)
		and bool(row["_id"].strip())
		and isinstance(row.get("score"), int)
		and not isinstance(row.get("score"), bool)
		and row["score"] >= 0
		and isinstance(row.get("runs"), int)
		and not isinstance(row.get("runs"), bool)
		and row["runs"] >= 0
	]
	if recent:
		lines.append(f"Daily history entries: {len(recent)}. Runs recorded: {sum(row['runs'] for row in recent)}.")
	elif days:
		lines.append("Lichess did not provide valid daily history entries.")
	else:
		lines.append("No daily history entries were returned.")
	if recent:
		best = max(recent, key=lambda row: row["score"])
		date = best.get("_id")
		date_text = f" on {date}" if isinstance(date, str) and date else ""
		lines.append(f"Best score in returned history: {best['score']}{date_text}.")
	return " ".join(lines)
