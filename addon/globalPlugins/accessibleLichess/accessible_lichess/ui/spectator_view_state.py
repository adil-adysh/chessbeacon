from dataclasses import dataclass


@dataclass(frozen=True)
class SpectatorBoardViewState:
	"""Initial board view values shared by spectator rendering and analysis navigation."""

	focused_square: str = "e4"
	white_at_bottom: bool = True

	@property
	def analysis_square(self) -> str:
		return self.focused_square
