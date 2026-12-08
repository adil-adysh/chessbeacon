"""Pure connection and synchronization announcement planning shared by board workspaces."""

from __future__ import annotations

from dataclasses import dataclass

from .speech import AnnouncementCategory, AnnouncementPriority


@dataclass(frozen=True)
class ConnectionAnnouncement:
	text: str
	category: AnnouncementCategory
	priority: AnnouncementPriority
	event_id: str


def plan_account_connection_announcement(
	previous: str | None,
	current: str,
	*,
	terminal_reason: str | None = None,
) -> ConnectionAnnouncement | None:
	"""Plan speech for one Lichess account-stream transition."""
	if previous == current:
		return None
	if current == "reconnecting":
		text = "Lost connection to Lichess. Reconnecting."
	elif current == "connected" and previous == "reconnecting":
		text = "Reconnected to Lichess."
	elif current == "failed":
		if terminal_reason == "authentication":
			text = "Lichess sign-in is no longer valid. Sign in again, then refresh challenges and games."
		elif terminal_reason == "permission":
			text = "Lichess refused access to account events for this token. Sign in again with the required scope."
		else:
			text = "Lichess account stream could not reconnect. Refresh challenges and games manually."
	else:
		return None
	return ConnectionAnnouncement(
		text,
		AnnouncementCategory.APPLICATION_STATE,
		AnnouncementPriority.NORMAL,
		"account-connection",
	)


def plan_game_connection_announcement(
	previous: str | None,
	current: str,
	*,
	terminal_reason: str | None = None,
) -> ConnectionAnnouncement | None:
	"""Plan speech for one online game-stream transition."""
	if previous == current:
		return None
	if current == "reconnecting":
		text = "Game connection lost. Waiting to reconnect; the server position is preserved."
	elif current == "playing" and previous == "reconnecting":
		text = "Game connection restored."
	elif current == "error":
		if terminal_reason == "authentication":
			text = "Lichess sign-in is no longer valid for this game. Sign in again, then refresh games."
		elif terminal_reason == "not_found":
			text = "That Lichess game is no longer available. Refresh games to see your current games."
		elif terminal_reason == "protocol":
			text = "The Lichess game stream sent an unsupported update. Refresh games to retry."
		else:
			text = "Could not reconnect to the Lichess game stream. Refresh games to retry."
	else:
		return None
	return ConnectionAnnouncement(
		text,
		AnnouncementCategory.APPLICATION_STATE,
		AnnouncementPriority.NORMAL,
		"game-connection",
	)


def plan_spectator_connection_announcement(
	previous: str | None,
	current: str,
	*,
	synchronized: bool,
	terminal_reason: str | None = None,
	announced_sync: bool = False,
	result_text: str | None = None,
) -> ConnectionAnnouncement | None:
	"""Plan speech for one public spectator connection transition."""
	if previous == current:
		return None
	if current == "reconnecting":
		return ConnectionAnnouncement(
			"Connection lost. Reconnecting.",
			AnnouncementCategory.APPLICATION_STATE,
			AnnouncementPriority.NORMAL,
			"spectator-connection-transition",
		)
	if current == "connected" and previous == "reconnecting":
		if announced_sync:
			return None
		text = (
			"Connected. Game position synchronized."
			if synchronized
			else "Connected. Waiting for the first confirmed position."
		)
		return ConnectionAnnouncement(
			text,
			AnnouncementCategory.APPLICATION_STATE,
			AnnouncementPriority.NORMAL,
			"spectator-connection-transition",
		)
	if current == "ended":
		detail = f" {result_text}" if result_text else ""
		return ConnectionAnnouncement(
			f"Game finished.{detail} The spectator stream has ended.",
			AnnouncementCategory.APPLICATION_STATE,
			AnnouncementPriority.CRITICAL,
			"spectator-game-finished",
		)
	if current == "failed":
		if terminal_reason == "not_found":
			text = "That Lichess game was not found or is no longer available."
		elif terminal_reason == "authentication":
			text = "Lichess rejected the spectator connection. The last confirmed position is preserved."
		elif terminal_reason == "protocol":
			text = "The spectator stream sent an unsupported update. The last confirmed position is preserved."
		else:
			text = "Could not reconnect. The last confirmed position is preserved."
		return ConnectionAnnouncement(
			text,
			AnnouncementCategory.APPLICATION_STATE,
			AnnouncementPriority.CRITICAL,
			"spectator-connection-transition",
		)
	return None


def plan_pgn_export_message(*, saved: bool, superseded: bool = False) -> str | None:
	"""Plan the user-facing PGN export outcome shared by every writer."""
	if saved:
		return "PGN saved."
	if superseded:
		return "The game changed while it was being saved. Save again before replacing it."
	return "Unable to save the PGN file."
