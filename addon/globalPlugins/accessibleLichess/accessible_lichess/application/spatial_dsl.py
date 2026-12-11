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


@dataclass(frozen=True)
class SpatialHelpEntry:
	"""User-facing reference stored with the spatial command grammar."""

	goal: str
	filters: tuple[str, ...]
	use_cases: tuple[tuple[str, str, str], ...]


SPATIAL_HELP: dict[str, SpatialHelpEntry] = {
	"control": SpatialHelpEntry("Compare geometric control, or ask who controls one square.", (
		"Optional color: white, black, both.", "Optional control: exclusive, contested, uncontrolled, superior, balanced.",
		"Optional occupancy: empty or occupied.", "Optional piece type: pawns, knights, bishops, rooks, queens, king.",
		"Optional region; alternatively give one square. A square can take only an optional color."), (
		("Find who controls a square", "Name the geometric controllers of d5 for black.", "control d5 black"),
		("Read the square's control for white", "Ask the same square question for white.", "control d5 white"),
		("Compare both sides on one square", "Report both sides' geometric controllers.", "control d5 both"),
		("Find white's empty-square advantage in the center", "Restrict white's exclusive control to empty center squares.", "control white exclusive empty center"),
		("Find contested occupied squares", "Show squares contested by either side that contain a piece.", "control contested occupied"),
		("Find squares uncontrolled by black", "List squares black does not geometrically control.", "control black uncontrolled"),
		("Compare bishop control", "Compare bishop control in the black kingside dark-square complex.", "control bishops black-kingside dark"),
		("Find balanced squares", "List squares with balanced control across the board.", "control balanced"),
		('Get a board-wide control map', 'Compare total control and use the regional finding to choose where to look.', 'control'),
		('Check an outpost candidate', "List both sides' geometric controllers of d5, including pinned pieces.", 'control d5'),
		('Count support on an advanced square', "Find White's geometric controllers without listing Black's pieces.", 'control e6 white brief'),
		('Find a disputed occupied square', 'Find occupied squares in the extended center controlled by both sides.', 'control contested occupied extended-center'),
		('Find holes in a flank', "Find dark squares on Black's kingside controlled by neither side.", 'control uncontrolled black-kingside dark'),
		('Find a local numerical edge', 'Find squares with more Black than White controllers.', 'control black superior center'),
		('Check pawn influence', 'Find central squares to which White pawns contribute geometric control.', 'control white pawns center'),
		('Check open-file influence', 'Find squares on c-file controlled by a rook of either color.', 'control both rooks file-c'),
		("Read the opponent's entire control map", 'Open a report of the squares Black controls and their controllers.', 'control black full'),
		('Check queen influence down a file', 'Find squares to which either queen contributes geometric control.', 'control queens file-d'),
		('Find king-controlled squares', "List places within White's territory controlled geometrically by White's king.", 'control white king white-territory'),
		("Check a knight's influence on a flank", 'Find kingside squares controlled by Black knights.', 'control black knights kingside'),
		("Read a square's controllers in the viewer", "Open the geometric control report for d5.", "control d5 details"),
	)),
	"square": SpatialHelpEntry("Read a square's occupant, control, legal access, pawn influence, and geography.", (
		"Required: one square name.", "Optional color: white, black, both.", "Optional detail: brief or full (details is accepted as full)."), (
		("Quickly identify a square", "Hear the occupant and control status in one sentence.", "square d5 brief"),
		("Inspect a square for black", "Focus the report on black's relationship to d5.", "square d5 black"),
		("Inspect a square for white", "Focus the report on white's relationship to d5.", "square d5 white"),
		("Compare both sides at a square", "Include both sides in the square report.", "square d5 both"),
		("Read a concise black square report", "Focus on black and speak one main finding.", "square d5 black brief"),
		("Read a concise white square report", "Focus on white and speak one main finding.", "square d5 white brief"),
		("Read both sides in detail", "Include both sides and open the full report.", "square d5 both full"),
		("Read the complete square report", "Open geography and the complete findings in the viewer.", "square d5 full"),
		('Inspect a tactical target', 'Hear the occupant, controllers and legal access for the side to move.', 'square d5'),
		('Check a potential landing square', 'Hear who controls e5 and which moves can legally reach it.', 'square e5 both'),
		('Check White support on an advanced square', "Focus on White's control and access to f6. Legal access requires White to move.", 'square f6 white'),
		('Check Black control near the king', "Count Black's geometric controllers of White's g2 square.", 'square g2 black brief'),
		('Read a promotion-square report', 'Inspect occupancy, pawn influence and any legal moves to a8.', 'square a8 full'),
	)),
	"access": SpatialHelpEntry("Find the side to move's legal moves to a square or region, grouped by destination.", (
		"Optional color: white, black, both. Legal moves are available for the side to move.",
		"Optional piece type: pawns, knights, bishops, rooks, queens, king.",
		"Optional occupancy: empty or occupied.", "Optional move kind: captures or quiet.",
		"Exclusive means only the mover's side controls the destination before moving. Uncontested means the other side has no control, even if neither side controls it.",
		"Optional region; alternatively give one square."), (
		("Find every legal route to d5", "Group legal moves by destination square.", "access d5"),
		("Find white's legal routes to center", "Focus on white's legal destinations in the center.", "access white center"),
		("Find knight routes to the c-file", "Limit legal destinations to knights and file c.", "access knights file-c"),
		("Find captures onto the center", "Keep captures whose destination is in the center.", "access captures center"),
		("Find quiet moves to empty squares", "Filter legal moves by quiet move and empty destination.", "access quiet empty"),
		("Find moves to occupied squares", "Keep destinations that currently contain a piece.", "access occupied"),
		("Find black bishop moves to occupied rank-four squares", "Combine a side, piece type, occupancy, and region filter.", "access black bishops occupied rank-4"),
		("Find uncontested destinations", "Check pre-move control of destinations; this does not certify tactical safety.", "access uncontested"),
		('Get an overview of available moves', 'Hear how many legal moves and distinct destinations the side to move has.', 'access brief'),
		('Find ways to enter the center', "Group the side to move's legal central moves by destination.", 'access center'),
		('Find quiet developing moves', 'Find non-capturing bishop moves to the extended center.', 'access bishops quiet extended-center'),
		('Look for an en passant capture', 'Find pawn captures landing on an empty square. This can occur with en passant.', 'access pawns captures empty'),
		('Find moves to exclusively controlled squares', "Require pre-move control by the mover's side and no opposing controller.", 'access exclusive kingside'),
		('Check legal entries near a king', "Read every legal move into Black's extended king zone.", 'access black-extended-king-zone full'),
		('Find captures on an occupied destination', 'List legal rook captures onto occupied squares on rank 7.', 'access rooks captures occupied rank-7'),
		('Find promotion choices', 'List legal pawn moves reaching a8, including each available promotion.', 'access white pawns a8 full'),
		("Check the other side's options when it is their turn", "Show Black's legal central moves when Black is to move.", 'access black center'),
		('Find queen moves to a flank', 'Find legal queen moves whose destination is on the kingside.', 'access queens kingside'),
		('Check legal king moves', 'Find quiet legal king moves. Castling is included when legal and in the selected area.', 'access king quiet full'),
		("Check for a capture on d5", "Find all legal captures that land on this specific square.", "access d5 captures"),
		("Read every legal move", "Open the full move report for the side to move.", "access details"),
	)),
	"region": SpatialHelpEntry("Compare occupancy, control, influence, and legal access in named areas.", (
		"Optional color: white, black, both.", "Use one or more predefined regions; names intersect and order does not matter.",
		"Use quadrants to compare all four quadrants. It can take a color or report option.",
		"Optional detail: brief or full."), (
		("Compare all quadrants", "Hear highlights drawn from all four quadrants; add full to inspect every quadrant.", "region quadrants"),
		("Inspect the dark squares in black's kingside", "Intersect a quadrant with one square-color complex.", "region black-kingside dark"),
		("Inspect a rank", "Use a named rank as a region.", "region rank-4"),
		("Inspect the white king's zone", "Use the squares around the current king, excluding the king square.", "region white-king-zone"),
		("Inspect the extended black king zone", "Use the larger area around the current black king.", "region black-extended-king-zone"),
		("Inspect light squares in white territory", "Combine a color complex and territory.", "region white-light white-territory"),
		("Inspect the queenside", "Use a board half as the named area.", "region queenside"),
		("Inspect the c-file inside black territory", "Intersect a file with a territory and open the complete report.", "region file-c black-territory full"),
		('Get a quick regional overview', 'Hear key findings for the main regions of the board.', 'region'),
		('Read the whole-board report', 'Inspect occupancy, geometric control, influence and legal reach across the board.', 'region board full'),
		('Check central activity', 'Find occupants, exclusive empty squares and legal entries in the extended center.', 'region extended-center'),
		("Inspect only White's presence", "Focus the queenside report on White's pieces and influence.", 'region queenside white'),
		("Look at the king's immediate surroundings", "Inspect the squares one king step from Black's current king.", 'region black-king-zone'),
		('Scan one side of a rank', 'Look at rank 7 on the kingside only.', 'region rank-7 kingside brief'),
		('Inspect an entire color complex', "Compare both sides' influence on light squares in White territory.", 'region white-light both'),
		("Read every quadrant", "Open a separate section for each of the four quadrants.", "region quadrants full"),
	)),
	"space": SpatialHelpEntry("Compare measurable square control and territory; this is not an engine evaluation.", (
		"Optional color: white, black, both.", "Optional region intersection.", "Optional detail: brief or full."), (
		("Compare the whole board", "Summarize the sides' spatial measurements.", "space"),
		("Compare center space", "Restrict measurements to the four central squares.", "space center"),
		("Compare the extended center", "Use the sixteen-square area from c3 through f6.", "space extended-center"),
		("Check white's space in black territory", "Focus the comparison on white within black territory.", "space white black-territory"),
		("Compare black's kingside space", "Focus the report on black within the kingside.", "space black kingside"),
		("Compare space in the queenside", "Restrict both sides' measurements to the queenside.", "space queenside"),
		("Compare white's space on light squares", "Use white's light-square complex.", "space white white-light"),
		("Read black's dark-square report", "Measure the intersection and open the detailed report.", "space black dark full"),
		('See where the sides differ most', 'Hear the strongest local control difference across the measured areas.', 'space brief'),
		('Compare the two sides on a flank', 'Find spatial differences on the queenside.', 'space queenside both'),
		("Check opposing influence near White's king", "Measure Black's control around White's current king.", 'space black white-extended-king-zone'),
		('Study one file in enemy territory', "Compare control on Black's half of the c-file.", 'space file-c black-territory'),
		('Read a color-complex comparison', 'Open the detailed comparison for dark squares in White territory.', 'space white-dark details'),
	)),
	"zones": SpatialHelpEntry("Locate connected areas whose squares share selected control characteristics.", (
		"Optional color: white, black, both.", "Optional control: exclusive, contested, uncontrolled, superior, balanced.",
		"Optional occupancy: empty or occupied.", "Optional region intersection.",
		"Optional connectivity: orthogonal (shared edge), diagonal (shared corner), adjacent (edge or corner).",
		"Default connectivity is diagonal for a single-color complex and orthogonal otherwise.",
		"Optional detail: brief or full."), (
		("Find the largest exclusive area", "Find the largest zones controlled exclusively by one side.", "zones exclusive"),
		("Find white's connected exclusive area", "Restrict exclusive zones to white control.", "zones white exclusive"),
		("Compare contested center zones", "Search only the intersection of contested squares and the center.", "zones contested center"),
		("Find uncontrolled empty squares", "Restrict the search to empty uncontrolled squares.", "zones uncontrolled empty"),
		("Find superior control on the e-file", "Intersect superior control with one file.", "zones superior file-e"),
		("Find controlled occupied squares", "Limit the zone search to occupied squares.", "zones occupied"),
		("Join dark squares by corners", "Group dark squares controlled by Black using shared corners.", "zones black dark diagonal"),
		("Join neighboring squares by edges or corners", "Use adjacent connectivity across the board.", "zones adjacent"),
		("Read all matching areas", "The complete report includes other zones and their members.", "zones exclusive full"),
		('Get a quick connectivity overview', 'Hear zone counts for the four default control categories.', 'zones brief'),
		('Locate unclaimed space on a flank', 'Group empty uncontrolled kingside squares sharing an edge.', 'zones uncontrolled empty kingside orthogonal'),
		("Find Black's numerical control zones", 'Group squares in the extended center where Black has more controllers.', 'zones black superior extended-center'),
		('Locate balanced occupied squares', 'Group occupied squares with equal nonzero control by both sides.', 'zones both balanced occupied center'),
		('Find connected squares around the king', "Find White-exclusive empty squares sharing an edge or corner near White's king.", 'zones white exclusive empty white-king-zone adjacent full'),
		('Check connected control on a dark-square complex', "Find Black's zones on dark squares inside Black's territory.", 'zones black black-dark diagonal'),
	)),
}


def spatial_help_examples() -> tuple[str, ...]:
	return tuple(example for entry in SPATIAL_HELP.values() for _, _, example in entry.use_cases)


def spatial_help_aliases() -> tuple[str, ...]:
	return tuple(SPATIAL_HELP)
