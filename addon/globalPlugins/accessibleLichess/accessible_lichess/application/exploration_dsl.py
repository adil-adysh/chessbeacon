"""Typed syntax and limits for ranked engine exploration."""

import re
from dataclasses import dataclass

EXPLORATION_ACTIONS = {
	"line": "analysis_line",
	"lines": "analysis_lines",
	"nextline": "analysis_nextline",
}
_SYNTAX = re.compile(r"(line|lines|nextline)\s+([^()]*)\(\s*([0-9]+)\s*(m)?\s*\)", re.IGNORECASE)
_RANK_PATH = re.compile(r"[0-9]+(?:\s*>\s*[0-9]+)*")


@dataclass(frozen=True)
class ExplorationLimits:
	max_plies: int = 20
	max_rank: int = 4
	max_lines: int = 4
	max_selectors: int = 8


@dataclass(frozen=True)
class ExplorationRequest:
	plies: int
	rank_path: tuple[int, ...] = ()
	line_count: int | None = None

	def validate(self, *, multiple: bool, limits: ExplorationLimits = ExplorationLimits()) -> None:
		if type(self.plies) is not int or not 1 <= self.plies <= limits.max_plies:
			raise ValueError(
				f"Requested {self.plies} plies, but line and nextline allow 1 to {limits.max_plies}. "
				"Try line 2>1(4)."
			)
		if multiple:
			if self.rank_path or type(self.line_count) is not int or not 1 <= self.line_count <= limits.max_lines:
				raise ValueError(
					f"Requested {self.line_count} candidates, but lines allows 1 to {limits.max_lines} "
					"without a rank path. Try lines 4(8)."
				)
			return
		if (
			self.line_count is not None or not 1 <= len(self.rank_path) <= limits.max_selectors
			or any(type(rank) is not int or not 1 <= rank <= limits.max_rank for rank in self.rank_path)
		):
			raise ValueError(
				f"Use 1 to {limits.max_selectors} ranks separated by >, each from 1 to {limits.max_rank}, "
				"as in line 2>1(4)."
			)
		if len(self.rank_path) > self.plies:
			raise ValueError(
				f"Requested {self.plies} plies for {len(self.rank_path)} ranks; "
				"the length cannot be shorter than the rank path."
			)


def parse_exploration(
	text: str, *, multiple: bool, limits: ExplorationLimits = ExplorationLimits()
) -> ExplorationRequest:
	if len(text) > 256:
		raise ValueError("Exploration command is too long. Try line 2>1(4).")
	match = _SYNTAX.fullmatch(text)
	if match is None:
		raise ValueError("Use line 2>1(4), lines 4(8), or nextline 1(4m).")
	action, selection, length, full_moves = match.groups()
	if (action.lower() == "lines") != multiple:
		raise ValueError("Use lines for a candidate count and line or nextline for a rank path.")
	plies = int(length) * (2 if full_moves else 1)
	selection = selection.strip()
	if multiple:
		if not selection.isascii() or not selection.isdecimal():
			raise ValueError(
				f"Candidate count must be a number from 1 to {limits.max_lines}; "
				f"got {selection or 'nothing'}. Try lines 4(8)."
			)
		request = ExplorationRequest(plies, line_count=int(selection))
	else:
		if not _RANK_PATH.fullmatch(selection):
			raise ValueError(f"Enter ranks 1 through {limits.max_rank} separated by >, as in line 2>1(4).")
		request = ExplorationRequest(plies, tuple(int(rank) for rank in selection.split(">")))
	request.validate(multiple=multiple, limits=limits)
	return request
