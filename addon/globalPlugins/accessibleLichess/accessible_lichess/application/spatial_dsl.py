"""Typed, deterministic parser for spatial inspection commands."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ..chess_core.board import parse_square
from ..chess_core.regions import region_names

REGIONS = frozenset(region_names())

PIECES = frozenset({"pawns", "knights", "bishops", "rooks", "queens", "king"})
COLORS = frozenset({"white", "black", "both"})
CONTROL_FILTERS = frozenset({"exclusive", "contested", "uncontrolled", "superior", "balanced"})
CONNECTIVITY = frozenset({"orthogonal", "diagonal", "adjacent"})


@dataclass(frozen=True)
class SpatialQuery:
	"""Normalized request shared by spatial command parsing and inspection dispatch.

	``regions`` contains predefined names whose square sets are intersected.
	``square`` is a python-chess square index. ``details`` corresponds to ``full``.
	"""

	action: str
	square: int | None = None
	color: str | None = None
	piece_type: str | None = None
	control: str | None = None
	occupancy: str | None = None
	movement: str | None = None
	regions: tuple[str, ...] = ()
	connectivity: str | None = None
	details: bool = False
	brief: bool = False


_COMMANDS = frozenset({"control", "square", "access", "region", "space", "zones"})


def parse_spatial_query(command: str, args: Sequence[str] = ()) -> SpatialQuery:
	"""Parse one spatial command, rejecting unknown, repeated, or inapplicable filters."""
	action = command.lower()
	if action not in _COMMANDS:
		raise ValueError(f"Unknown spatial command: {command}")
	tokens = [str(arg).lower() for arg in args]
	detail = [token for token in tokens if token in {"brief", "full", "details"}]
	if len(detail) > 1:
		raise ValueError("Choose brief or full once, for example control full.")
	tokens = [token for token in tokens if token not in {"brief", "full", "details"}]
	details = bool(detail and detail[0] != "brief")
	brief = detail == ["brief"]

	square = None

	color = piece_type = control = occupancy = movement = connectivity = None
	regions: list[str] = []
	for token in tokens:
		if token in COLORS:
			if color is not None:
				raise ValueError("Choose only one color: white, black, or both.")
			color = token
		elif token in PIECES:
			if piece_type is not None:
				raise ValueError("Choose one piece type.")
			piece_type = token
		elif token in CONTROL_FILTERS or action == "access" and token in {"uncontested"}:
			if control is not None:
				raise ValueError("Choose one control filter.")
			control = token
		elif token in {"empty", "occupied"}:
			if occupancy is not None:
				raise ValueError("Choose empty or occupied, not both.")
			occupancy = token
		elif token in {"captures", "quiet"}:
			if movement is not None:
				raise ValueError("Choose captures or quiet, not both.")
			movement = token
		elif token in CONNECTIVITY:
			if connectivity is not None:
				raise ValueError("Choose one connectivity: orthogonal, diagonal, or adjacent.")
			connectivity = token
		elif token == "quadrants" and action == "region":
			if regions:
				raise ValueError("Use region quadrants by itself.")
			regions.append(token)
		elif token in REGIONS:
			if token in regions:
				raise ValueError("Use each predefined region once, for example region center dark.")
			regions.append(token)
		elif action in {"control", "access", "square"} and square is None and len(token) == 2 and token[0] in "abcdefgh" and token[1] in "12345678":
			try:
				square = parse_square(token)
			except ValueError:
				raise ValueError(f"Unknown spatial argument: {token}.") from None
		else:
			raise ValueError(f"Unknown {action} argument: {token}.")

	allowed = {
		"control": {"color", "piece_type", "control", "occupancy", "regions", "square"},
		"square": {"color"},
		"access": {"color", "piece_type", "control", "occupancy", "movement", "regions", "square"},
		"region": {"color", "regions"},
		"space": {"color", "regions"},
		"zones": {"color", "control", "occupancy", "regions", "connectivity"},
	}[action]
	values = {"color": color, "piece_type": piece_type, "control": control, "occupancy": occupancy,
		"movement": movement, "regions": tuple(regions), "connectivity": connectivity}
	for key, value in values.items():
		if value and key not in allowed:
			raise ValueError(f"{key.replace('_', ' ')} does not apply to {action}.")
	if action == "square" and square is None:
		raise ValueError("Use square <square>, for example square d5.")
	if "quadrants" in regions and len(regions) != 1:
		raise ValueError("Use region quadrants without another region.")
	if action == "access" and control not in {None, "exclusive", "uncontested"}:
		raise ValueError("Use access exclusive or access uncontested.")
	if action == "control" and square is not None and (piece_type or control or occupancy):
		raise ValueError("Square control takes only an optional color.")
	if square is not None and regions:
		raise ValueError("Choose a square or a region, for example access d5 or access center.")
	return SpatialQuery(
		action, square, color, piece_type, control, occupancy, movement,
		tuple(name for name in (*region_names(), 'quadrants') if name in regions), connectivity, details, brief,
	)


SPATIAL_HELP = {
	"control": (
		"Compare geometric square control or list the controllers of one square.",
		("control", "control d5 black", "control white exclusive empty", "control black bishops center", "control balanced"),
		("Colors: white, black, both. Control: exclusive, contested, uncontrolled, balanced, superior. "
		"Optionally filter by occupancy, piece type, or region."),
	),
	"square": (
		"Describe occupancy, square color, controllers, pawn influence, legal access, and region membership.",
		("square d5", "square d5 white", "square d5 brief", "square d5 full"),
		"Supply one square. Optionally choose white, black, or both.",
	),
	"access": (
		"Find legal moves reaching a square or region for the side to move.",
		("access", "access d5", "access white center", "access knights file-c", "access captures", "access uncontested"),
		("Filters: color, piece type, empty, occupied, captures, quiet, exclusive, uncontested. "
		"Uncontested describes pre-move control. It is independent of tactical safety."),
	),
	"region": (
		"Compare occupancy, control, influence, and legal accessibility in predefined regions.",
		("region", "region quadrants", "region black-kingside dark", "region file-c black-territory full"),
		"Use any predefined region or intersection. An optional color focuses the report.",
	),
	"space": (
		"Compare measurable territory and control for either side.",
		("space", "space center", "space white black-territory", "space black-dark full"),
		"Use an optional color and predefined regions. The comparison contains no evaluation score.",
	),
	"zones": (
		"Find connected groups of squares with shared control characteristics.",
		("zones", "zones white", "zones exclusive", "zones contested center", "zones white exclusive black-light diagonal"),
		("Connectivity: orthogonal (shared edge), diagonal (shared corner), adjacent (either). "
		"Single-color complexes default to diagonal; other regions default to orthogonal."),
	),
}


def spatial_help_examples() -> tuple[str, ...]:
	return tuple(example for _, examples, _ in SPATIAL_HELP.values() for example in examples)


def spatial_help_aliases() -> tuple[str, ...]:
	return tuple(SPATIAL_HELP)
