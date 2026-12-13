from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from uuid import uuid4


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


class AnalysisRequestType(str, Enum):
	"""Information or action requested from an engine calculation."""

	EVALUATION = "evaluation"
	BEST_MOVE = "best_move"
	CANDIDATE = "candidate"
	OPEN_LINE = "open_line"
	APPLY_BEST_MOVE = "apply_best_move"
	AUTOMATIC_ANALYSIS = "automatic_analysis"
	REFINEMENT = "refinement"
	PREFETCH = "prefetch"


class AnalysisRequestOrigin(str, Enum):
	USER_QUERY = "user_query"
	USER_ACTION = "user_action"
	AUTOMATIC = "automatic"
	EXPLORATION = "exploration"
	PREFETCH = "prefetch"


class AnalysisCompleteness(str, Enum):
	PRELIMINARY = "preliminary"
	COMPLETE = "complete"


@dataclass(frozen=True)
class AnalysisTarget:
	"""Stable identity for the exact position and authorization being analyzed."""

	workspace_id: str
	source_identity: str
	position_id: str
	fen: str
	authorization_context: str
	policy_revision: int | None
	workspace_revision: int | None = None

	def __post_init__(self) -> None:
		if not all((self.workspace_id, self.source_identity, self.position_id, self.fen)):
			raise ValueError("Analysis target identity fields must not be empty")
		if self.policy_revision is not None and self.policy_revision < 0:
			raise ValueError("Policy revision must be nonnegative")
		if self.workspace_revision is not None and self.workspace_revision < 0:
			raise ValueError("Workspace revision must be nonnegative")


@dataclass(frozen=True)
class AnalysisRequest:
	"""A presentation request kept distinct from the calculation that can satisfy it."""

	target: AnalysisTarget
	request_type: AnalysisRequestType
	origin: AnalysisRequestOrigin
	options: EngineOptions
	requested_rank: int | None = None
	completeness: AnalysisCompleteness = AnalysisCompleteness.COMPLETE
	request_id: str = ""

	def __post_init__(self) -> None:
		object.__setattr__(self, "request_type", AnalysisRequestType(self.request_type))
		object.__setattr__(self, "origin", AnalysisRequestOrigin(self.origin))
		object.__setattr__(self, "completeness", AnalysisCompleteness(self.completeness))
		if self.requested_rank is not None and (
			isinstance(self.requested_rank, bool)
			or not isinstance(self.requested_rank, int)
			or self.requested_rank < 1
		):
			raise ValueError("Candidate rank must be a positive integer")
		if not isinstance(self.options, EngineOptions):
			raise TypeError("Analysis requests require an EngineOptions snapshot")
		if not self.request_id:
			object.__setattr__(self, "request_id", uuid4().hex)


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
	verbosity: str = "intermediate"
	prefetch: bool = False
	node_limit: int | None = None
	installation_id: str | None = None
	version: str | None = None
	executable_fingerprint: str | None = None
	uci_options: tuple[tuple[str, str | int | bool], ...] = ()

	def __post_init__(self) -> None:
		object.__setattr__(
			self,
			"uci_options",
			tuple(sorted((str(k), v) for k, v in self.uci_options)),
		)


class EngineOptionKind(str, Enum):
	CHECK = "check"
	SPIN = "spin"
	COMBO = "combo"
	STRING = "string"
	BUTTON = "button"


@dataclass(frozen=True)
class EngineOptionSpec:
	"""Metadata for one UCI option advertised by an engine."""

	name: str
	kind: EngineOptionKind
	default: str | int | bool | None = None
	minimum: int | None = None
	maximum: int | None = None
	choices: tuple[str, ...] = ()
	managed_by_app: bool = False

	def __post_init__(self) -> None:
		object.__setattr__(self, "choices", tuple(str(c) for c in self.choices))


@dataclass(frozen=True)
class EngineCapabilities:
	"""Advertised UCI options and requested preferences the engine skipped."""

	advertised_options: frozenset[str]
	unsupported_requested: frozenset[str]
	multipv_supported: bool
	option_specs: tuple[EngineOptionSpec, ...] = ()

	def __post_init__(self) -> None:
		object.__setattr__(self, "advertised_options", frozenset(self.advertised_options))
		object.__setattr__(self, "unsupported_requested", frozenset(self.unsupported_requested))
		object.__setattr__(self, "option_specs", tuple(self.option_specs))

	def option_spec(self, name: str) -> EngineOptionSpec | None:
		for spec in self.option_specs:
			if spec.name == name:
				return spec
		return None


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


class EngineHealth(str, Enum):
	UNKNOWN = "unknown"
	READY = "ready"
	MISSING_EXECUTABLE = "missing_executable"
	VALIDATION_FAILED = "validation_failed"
	VALIDATION_PENDING = "validation_pending"
	INCOMPATIBLE = "incompatible"


class EnginePreset(str, Enum):
	LIGHTWEIGHT = "lightweight"
	BALANCED = "balanced"
	PERFORMANCE = "performance"
	CUSTOM = "custom"


class EngineRole(str, Enum):
	ANALYSIS = "analysis"
	OPPONENT = "opponent"


class InstallState(str, Enum):
	AVAILABLE = "available"
	RESOLVING_RELEASE = "resolving_release"
	DOWNLOADING = "downloading"
	VERIFYING = "verifying"
	EXTRACTING = "extracting"
	TESTING = "testing"
	COMMITTING = "committing"
	INSTALLED = "installed"
	CANCELLING = "cancelling"
	CANCELLED = "cancelled"
	FAILED = "failed"

	@property
	def is_active(self) -> bool:
		return self in {
			InstallState.RESOLVING_RELEASE,
			InstallState.DOWNLOADING,
			InstallState.VERIFYING,
			InstallState.EXTRACTING,
			InstallState.TESTING,
			InstallState.COMMITTING,
			InstallState.CANCELLING,
		}


@dataclass(frozen=True)
class EngineInstallation:
	"""Persistent identity and metadata for one managed or external UCI engine."""

	installation_id: str
	family_id: str
	provider_id: str | None
	display_name: str
	version: str | None
	executable_path: str
	platform: str
	architecture: str
	managed: bool
	artifact_digest: str | None = None
	uci_name: str | None = None
	uci_author: str | None = None
	installed_at: str | None = None
	release_tag: str | None = None
	download_url: str | None = None
	source_url: str | None = None
	license_name: str | None = None
	build_variant: str | None = None
	health: EngineHealth = EngineHealth.UNKNOWN
	executable_fingerprint: str | None = None
	capability_status: str = "unprobed"
	capabilities: EngineCapabilities | None = None
	install_dir: str | None = None


@dataclass(frozen=True)
class EngineProfile:
	"""Engine-specific resource and UCI option preferences."""

	installation_id: str
	threads: int = 1
	hash_mb: int = 64
	preset: EnginePreset = EnginePreset.BALANCED
	uci_options: tuple[tuple[str, str | int | bool], ...] = ()

	def __post_init__(self) -> None:
		object.__setattr__(
			self,
			"uci_options",
			tuple(sorted((str(k), v) for k, v in self.uci_options)),
		)

	def uci_options_dict(self) -> dict[str, str | int | bool]:
		return dict(self.uci_options)


@dataclass(frozen=True)
class AnalysisProfile:
	"""Global analysis search preferences."""

	multipv: int = 3
	time_limit: float = 2.0
	depth_limit: int | None = None
	node_limit: int | None = None
	pv_length: int = 12


@dataclass(frozen=True)
class PresentationPreferences:
	"""Global engine speech and prefetch preferences."""

	verbosity: str = "intermediate"
	prefetch: bool = False


class EngineAnnouncementMode(str, Enum):
	"""How much of a completed engine result is spoken without being asked."""

	OFF = "off"
	BEST_MOVE = "bestMove"
	EVALUATION = "evaluation"
	LINE = "line"


class EngineAnnouncementTrigger(str, Enum):
	"""When an automatic engine announcement is allowed to speak."""

	EVERY_RESULT = "everyResult"
	POSITION_CHANGE = "positionChange"


@dataclass(frozen=True)
class EngineAnnouncementPolicy:
	"""Saved user control over automatic engine speech.

	``mode`` decides what is said; ``trigger`` decides when. Explicit requests
	(evaluation, best move, candidate selection) never consult this policy,
	because the user asked for them directly.
	"""

	mode: EngineAnnouncementMode = EngineAnnouncementMode.LINE
	trigger: EngineAnnouncementTrigger = EngineAnnouncementTrigger.EVERY_RESULT

	def __post_init__(self) -> None:
		object.__setattr__(self, "mode", EngineAnnouncementMode(self.mode))
		object.__setattr__(self, "trigger", EngineAnnouncementTrigger(self.trigger))

	@property
	def speaks(self) -> bool:
		return self.mode is not EngineAnnouncementMode.OFF

	@property
	def speaks_once_per_position(self) -> bool:
		return self.trigger is EngineAnnouncementTrigger.POSITION_CHANGE


@dataclass(frozen=True)
class EngineValidationResult:
	"""Outcome of a bounded UCI engine handshake and capability probe."""

	ok: bool
	deferred: bool = False
	uci_name: str | None = None
	uci_author: str | None = None
	capabilities: EngineCapabilities | None = None
	fingerprint: str | None = None
	error: str | None = None
	reason_code: str | None = None


@dataclass(frozen=True)
class HostHardwareInfo:
	"""Detected host OS and CPU architecture for compatible asset selection."""

	os_name: str
	native_arch: str
	process_arch: str
	is_emulated: bool = False
	cpu_features: frozenset[str] = frozenset()

	def __post_init__(self) -> None:
		object.__setattr__(self, "cpu_features", frozenset(self.cpu_features))


@dataclass(frozen=True)
class ReleaseAsset:
	"""One downloadable archive asset belonging to an engine release."""

	name: str
	download_url: str
	size_bytes: int | None
	sha256_digest: str | None
	platform: str
	architecture: str
	build_variant: str
	is_universal: bool = False
	recommended_score: int = 0


@dataclass(frozen=True)
class EngineRelease:
	"""One discoverable release from an engine provider."""

	provider_id: str
	version: str
	release_tag: str
	display_name: str
	published_at: str | None
	is_prerelease: bool
	is_draft: bool
	source_url: str | None
	license_name: str | None
	release_notes_url: str | None
	assets: tuple[ReleaseAsset, ...] = ()

	def __post_init__(self) -> None:
		object.__setattr__(self, "assets", tuple(self.assets))
