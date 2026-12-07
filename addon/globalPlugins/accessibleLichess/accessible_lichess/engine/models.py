from dataclasses import dataclass
from enum import Enum


class AnalysisStatus(str, Enum):
	NOT_CONFIGURED = "not_configured"
	IDLE = "idle"
	STARTING = "starting"
	ANALYZING = "analyzing"
	PROVISIONAL = "provisional"
	STOPPING = "stopping"
	COMPLETE = "complete"
	CANCELLED = "cancelled"
	ERROR = "error"
	SHUTDOWN = "shutdown"


class EngineDifficulty(str, Enum):
	BEGINNER = "beginner"
	EASY = "easy"
	MEDIUM = "medium"
	HARD = "hard"
	MAXIMUM = "maximum"

	@property
	def target_elo(self) -> int:
		return {
			EngineDifficulty.BEGINNER: 800,
			EngineDifficulty.EASY: 1200,
			EngineDifficulty.MEDIUM: 1600,
			EngineDifficulty.HARD: 2000,
			EngineDifficulty.MAXIMUM: 2400,
		}[self]

	@property
	def skill_level(self) -> int:
		return {
			EngineDifficulty.BEGINNER: 0,
			EngineDifficulty.EASY: 5,
			EngineDifficulty.MEDIUM: 10,
			EngineDifficulty.HARD: 15,
			EngineDifficulty.MAXIMUM: 20,
		}[self]

	@property
	def fallback_seconds(self) -> float:
		return {
			EngineDifficulty.BEGINNER: 0.25,
			EngineDifficulty.EASY: 0.5,
			EngineDifficulty.MEDIUM: 1.0,
			EngineDifficulty.HARD: 2.0,
			EngineDifficulty.MAXIMUM: 3.0,
		}[self]


@dataclass(frozen=True)
class OpponentMoveResult:
	session_id: str
	request_id: str
	position_revision: int
	uci: str | None
	effective_strength: str
	error: str | None = None
	cancelled: bool = False


@dataclass(frozen=True)
class EngineOptions:
	path: str | None = None
	threads: int = 1
	hash_mb: int = 64
	multipv: int = 3
	time_limit: float = 2.0
	depth_limit: int | None = None
	pv_length: int = 12
	verbosity: str = "standard"
	prefetch: bool = False
	node_limit: int | None = None


@dataclass(frozen=True)
class EngineCapabilities:
	"""Advertised UCI options and requested preferences the engine skipped."""

	advertised_options: frozenset[str]
	unsupported_requested: frozenset[str]
	multipv_supported: bool

	def __post_init__(self) -> None:
		object.__setattr__(self, "advertised_options", frozenset(self.advertised_options))
		object.__setattr__(self, "unsupported_requested", frozenset(self.unsupported_requested))


@dataclass(frozen=True)
class EngineErrorInfo:
	code: str
	message: str


@dataclass(frozen=True)
class Variation:
	rank: int
	score_cp: int | None
	mate: int | None
	uci_moves: tuple[str, ...]
	san_moves: tuple[str, ...]
	depth: int | None

	def __post_init__(self) -> None:
		object.__setattr__(self, "uci_moves", tuple(self.uci_moves))
		object.__setattr__(self, "san_moves", tuple(self.san_moves))

	@property
	def principal_variation(self) -> str:
		return " ".join(self.san_moves)


@dataclass(frozen=True)
class AnalysisResult:
	fen: str
	search_id: str
	position_id: str
	depth: int | None
	elapsed_ms: int
	nodes: int | None
	variations: tuple[Variation, ...]
	status: AnalysisStatus
	error: EngineErrorInfo | None = None
	cache_hit: bool = False

	def __post_init__(self) -> None:
		object.__setattr__(self, "variations", tuple(self.variations))

	@property
	def best_move_uci(self) -> str | None:
		return self.variations[0].uci_moves[0] if self.variations and self.variations[0].uci_moves else None

	@property
	def best_move_san(self) -> str | None:
		return self.variations[0].san_moves[0] if self.variations and self.variations[0].san_moves else None


@dataclass(frozen=True)
class ExplorationBudgets:
	per_stage_seconds: float = 10.0
	overall_seconds: float = 60.0


@dataclass(frozen=True)
class ExplorationDecision:
	"""Ranked search at the position before the indexed move. Scores are White-oriented."""

	ply: int
	fen: str
	variation: Variation
	cache_hit: bool


@dataclass(frozen=True)
class ExplorationLineResult:
	rank_path: tuple[int, ...]
	uci_moves: tuple[str, ...]
	san_moves: tuple[str, ...]
	final_fen: str
	score_cp: int | None
	mate: int | None
	depth: int | None
	stage_depths: tuple[int, ...]
	elapsed_ms: int
	settings: EngineOptions
	complete: bool
	explanation: str | None = None
	terminal_result: str | None = None
	decisions: tuple[ExplorationDecision, ...] = ()

	def __post_init__(self) -> None:
		object.__setattr__(self, "rank_path", tuple(self.rank_path))
		object.__setattr__(self, "uci_moves", tuple(self.uci_moves))
		object.__setattr__(self, "san_moves", tuple(self.san_moves))
		object.__setattr__(self, "stage_depths", tuple(self.stage_depths))
		object.__setattr__(self, "decisions", tuple(self.decisions))

	@property
	def rank(self) -> int:
		"""Root candidate rank used by both ordinary and staged line previews."""
		return self.rank_path[0] if self.rank_path else 0


@dataclass(frozen=True)
class ExplorationResult:
	job_id: str
	source_position_id: str
	lines: tuple[ExplorationLineResult, ...]
	requested_plies: int
	complete: bool
	error: str | None = None
	requested_count: int | None = None
	available_count: int = 0
	elapsed_ms: int = 0

	def __post_init__(self) -> None:
		object.__setattr__(self, "lines", tuple(self.lines))
