from dataclasses import dataclass
from enum import Enum


class AnalysisStatus(str, Enum):
	NOT_CONFIGURED = "not_configured"
	IDLE = "idle"
	STARTING = "starting"
	ANALYZING = "analyzing"
	STOPPING = "stopping"
	COMPLETE = "complete"
	CANCELLED = "cancelled"
	ERROR = "error"
	SHUTDOWN = "shutdown"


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

	def __post_init__(self) -> None:
		object.__setattr__(self, "variations", tuple(self.variations))

	@property
	def best_move_uci(self) -> str | None:
		return self.variations[0].uci_moves[0] if self.variations and self.variations[0].uci_moves else None

	@property
	def best_move_san(self) -> str | None:
		return self.variations[0].san_moves[0] if self.variations and self.variations[0].san_moves else None
