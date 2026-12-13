"""Pure online activity projection over existing session and repository state."""

from __future__ import annotations

from dataclasses import dataclass

from ..application.online_activity import (
	AccountActivityState,
	GameLifecycle,
	GameOrigin,
	InteractionMode,
	MatchmakingState,
	OnlineActivitySnapshot,
	OnlineSurface,
)
from ..lichess.models import MoveSubmissionState, OnlineSessionState

__all__ = [
	"AccountActivityState",
	"GameLifecycle",
	"GameOrigin",
	"MatchmakingState",
	"OnlineActivityView",
	"OnlineSurface",
	"project_online_activity",
]


@dataclass(frozen=True)
class OnlineActivityView:
	phase: str
	title: str
	status: str
	selected_game_id: str | None
	current_game_id: str | None
	position_source_id: str | None
	game_connection: OnlineSessionState | None
	matchmaking: MatchmakingState
	historical_position: bool
	draw_offer_by: str | None
	pending_move: MoveSubmissionState | None
	pending_action: str | None
	challenge_repository_fresh: bool
	active_games_fresh: bool
	policy_allows_move: bool
	analysis_allowed: bool
	account_section_visible: bool
	lobby_section_visible: bool
	challenge_section_visible: bool
	board_visible: bool
	board_inspection_enabled: bool
	board_move_enabled: bool
	command_input_visible: bool
	history_navigation_visible: bool
	result_actions_visible: bool
	save_pgn_visible: bool
	save_pgn_enabled: bool
	retry_sync_visible: bool
	retry_sync_enabled: bool
	fallback_focus: str
	activity_visible: bool
	game_origin: GameOrigin = GameOrigin.UNKNOWN
	review_visible: bool = False
	rematch_visible: bool = False
	find_another_visible: bool = False
	follow_opponent_visible: bool = False
	open_game_page_visible: bool = False

	@property
	def game_present(self) -> bool:
		return self.current_game_id is not None

	@property
	def account_panel_visible(self) -> bool:
		return self.activity_visible and self.account_section_visible and not self.game_present

	@property
	def lobby_visible(self) -> bool:
		return self.activity_visible and self.lobby_section_visible and not self.game_present

	@property
	def challenge_panel_visible(self) -> bool:
		return self.activity_visible and self.challenge_section_visible

	@property
	def games_panel_visible(self) -> bool:
		return self.activity_visible and (
			self.lobby_section_visible or self.board_visible or self.game_present
		)


def project_online_activity(state: OnlineActivitySnapshot) -> OnlineActivityView:
	"""Project the primary online surface without changing any authoritative state."""
	can_show_lobby = state.authenticated
	activity_visible = state.current_activity is OnlineSurface.PLAY_ONLINE
	game_present = state.game is not GameLifecycle.NONE
	active = state.game is GameLifecycle.ACTIVE
	board = state.has_position_source and game_present
	move_pending = state.pending_move in {
		MoveSubmissionState.SUBMITTING,
		MoveSubmissionState.PENDING_CONFIRMATION,
	}
	move_enabled = (
		active and state.game_connection is OnlineSessionState.PLAYING and not state.historical_position
		and state.interaction_mode is InteractionMode.PLAY and state.player_to_move
		and not move_pending and state.pending_action is None and state.policy_allows_move
	)
	phase = state.matchmaking.value if not game_present else state.game.value
	if state.game is GameLifecycle.NONE:
		if state.account is AccountActivityState.SIGNED_OUT:
			status = "Not connected to Lichess. Sign in to find or resume a game."
		elif state.account is AccountActivityState.CONNECTING:
			status = "Connecting to Lichess."
		elif state.account is AccountActivityState.SYNCHRONIZING:
			status = "Connected to Lichess. Synchronizing games and challenges."
		elif state.account is AccountActivityState.RECONNECTING:
			status = "Lichess connection lost. Reconnecting; game lists may be out of date."
		elif state.account is AccountActivityState.FAILED:
			status = "Lichess connection failed. Retry the connection to continue."
		elif state.matchmaking is MatchmakingState.CONFIGURING:
			status = "Configure a public game search, then start it when ready."
		elif state.matchmaking is MatchmakingState.SEARCHING:
			status = "Searching for a public game."
		elif state.matchmaking is MatchmakingState.CANCELING:
			status = "Canceling the public game search."
		elif state.matchmaking is MatchmakingState.MATCH_FOUND:
			status = "A game was found. Connecting to the game board."
		elif state.matchmaking is MatchmakingState.FAILED:
			status = "The public game search failed. Review its status and try again."
		elif not state.active_games_fresh or not state.challenge_repository_fresh:
			status = "Connected to Lichess. Some lobby lists are stale; refresh before acting on them."
		else:
			status = "Choose a public game, create a challenge, or open an ongoing game."
		return OnlineActivityView(
			phase=phase, title="Play Online", status=status,
			selected_game_id=state.selected_game_id,
			current_game_id=state.current_game_id,
			position_source_id=state.position_source_id,
			game_connection=state.game_connection,
			matchmaking=state.matchmaking,
			historical_position=state.historical_position,
			draw_offer_by=state.draw_offer_by,
			pending_move=state.pending_move,
			pending_action=state.pending_action,
			challenge_repository_fresh=state.challenge_repository_fresh,
			active_games_fresh=state.active_games_fresh,
			policy_allows_move=state.policy_allows_move,
			analysis_allowed=state.policy_allows_analysis,
			account_section_visible=True, lobby_section_visible=can_show_lobby,
			challenge_section_visible=can_show_lobby, board_visible=False,
			board_inspection_enabled=False, board_move_enabled=False,
			command_input_visible=False, history_navigation_visible=False,
			result_actions_visible=False,
			save_pgn_visible=False,
			save_pgn_enabled=False,
			retry_sync_visible=False,
			retry_sync_enabled=False,
			fallback_focus=(
				"connect_account" if not can_show_lobby
				else "find_public_game" if state.account is AccountActivityState.READY
				else "refresh_games"
			),
			activity_visible=activity_visible,
			game_origin=state.game_origin,
		)
	if state.game is GameLifecycle.CONNECTING and state.game_connection is OnlineSessionState.ERROR:
		status = "The game connection failed before a position arrived. Retry the game connection."
	elif state.game is GameLifecycle.CONNECTING:
		status = "Connecting to the selected game. The position is not confirmed yet."
	elif state.game is GameLifecycle.FINALIZING:
		status = "Final game synchronization is pending. The last confirmed position remains available for inspection."
	elif state.game is GameLifecycle.COMPLETED:
		status = state.game_result or "Game completed."
	elif state.game_connection is OnlineSessionState.RECONNECTING:
		status = "Reconnecting to the game. The last confirmed position remains available for inspection."
	elif state.game_connection is OnlineSessionState.ERROR:
		status = "The game connection failed. The last confirmed position remains available for inspection."
	else:
		status = "Online game active."
		if state.game is GameLifecycle.ACTIVE:
			updates = []
			if state.pending_move is MoveSubmissionState.SUBMITTING:
				updates.append("Move submission is in progress.")
			elif state.pending_move is MoveSubmissionState.PENDING_CONFIRMATION:
				updates.append("Move sent. Waiting for Lichess to confirm it.")
			elif state.pending_move is MoveSubmissionState.REJECTED:
				updates.append("Lichess did not accept the last move.")
			if state.draw_offer_by is not None:
				if state.draw_offer_by == state.player_color:
					updates.append("You offered a draw. Waiting for your opponent.")
				else:
					updates.append("Your opponent offered a draw. Accept or decline the offer.")
			if state.opponent_gone:
				updates.append(
					"You can now claim victory or a draw."
					if state.claim_eligible
					else "Your opponent disconnected. Claim actions become available when the countdown ends."
				)
			if updates:
				status = " ".join(updates)
	result_actions = activity_visible and state.game is GameLifecycle.COMPLETED
	return OnlineActivityView(
		phase=phase, title="Game Finished" if state.game is GameLifecycle.COMPLETED else "Play Online",
		status=status,
		selected_game_id=state.selected_game_id,
		current_game_id=state.current_game_id,
		position_source_id=state.position_source_id,
		game_connection=state.game_connection,
		matchmaking=state.matchmaking,
		historical_position=state.historical_position,
		draw_offer_by=state.draw_offer_by,
		pending_move=state.pending_move,
		pending_action=state.pending_action,
		challenge_repository_fresh=state.challenge_repository_fresh,
		active_games_fresh=state.active_games_fresh,
		policy_allows_move=state.policy_allows_move,
		analysis_allowed=state.policy_allows_analysis,
		account_section_visible=False,
		lobby_section_visible=False, challenge_section_visible=False,
		board_visible=board, board_inspection_enabled=board,
		board_move_enabled=move_enabled,
		command_input_visible=board,
		history_navigation_visible=board,
		result_actions_visible=result_actions,
		save_pgn_visible=(
			activity_visible and state.game is GameLifecycle.COMPLETED
			and state.can_export_completed_game
		),
		save_pgn_enabled=(
			activity_visible and state.game is GameLifecycle.COMPLETED
			and state.can_export_completed_game and not state.completed_export_pending
		),
		retry_sync_visible=(
			activity_visible and state.game is not GameLifecycle.NONE
			and (state.game is GameLifecycle.FINALIZING or state.game_connection is OnlineSessionState.ERROR)
		),
		retry_sync_enabled=(
			activity_visible and state.game is not GameLifecycle.NONE
			and (state.game is GameLifecycle.FINALIZING or state.game_connection is OnlineSessionState.ERROR)
			and not state.final_sync_pending
		),
		fallback_focus="board" if board else "online_status",
		activity_visible=activity_visible,
		game_origin=state.game_origin,
		review_visible=result_actions and state.review_available,
		rematch_visible=result_actions and state.rematch_available,
		find_another_visible=result_actions and state.find_another_available,
		follow_opponent_visible=result_actions and state.follow_opponent_available,
		open_game_page_visible=result_actions and state.open_game_page_available,
	)
