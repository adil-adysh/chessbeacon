"""Pure-Python account status formatting shared by main menu, account view, and activities."""

from __future__ import annotations

from ..application.lichess_platform import AccountAuthStatus, AccountStateSnapshot


def format_account_summary_label(snapshot: AccountStateSnapshot) -> str:
	"""Format concise centralized Lichess account status for the main menu and dialogs."""
	if snapshot.status is AccountAuthStatus.VERIFIED and snapshot.username:
		return f"Lichess: Connected as {snapshot.username}. Manage sign-out in Lichess Account."
	if snapshot.status is AccountAuthStatus.RESTORING:
		if snapshot.username:
			return f"Lichess: Restoring saved account ({snapshot.username})…"
		return "Lichess: Restoring saved account…"
	if snapshot.status is AccountAuthStatus.AUTHORIZING:
		return "Lichess: Waiting for browser sign-in…"
	if snapshot.status is AccountAuthStatus.DISCONNECTING:
		return "Lichess: Disconnecting…"
	if snapshot.status is AccountAuthStatus.TEMPORARILY_UNAVAILABLE:
		if snapshot.username:
			return (
				f"Lichess: Saved account {snapshot.username} (offline — verification temporarily unavailable)."
			)
		return "Lichess: Account verification temporarily unavailable while offline."
	if snapshot.status is AccountAuthStatus.MISSING_PERMISSIONS:
		return "Lichess: Additional permissions required. Open Lichess Account to sign in again."
	if snapshot.status is AccountAuthStatus.REVOKED_OR_INVALID:
		return "Lichess: Saved session expired or was revoked. Open Lichess Account to sign in."
	return "Lichess: Not connected. Open Lichess Account to sign in."


def format_account_details_text(snapshot: AccountStateSnapshot) -> str:
	"""Format detailed read-only status for the centralized Lichess Account dialog."""
	lines: list[str] = [f"Status: {format_account_summary_label(snapshot)}"]
	if snapshot.username:
		lines.append(f"Username: {snapshot.username}")
	if snapshot.granted_scopes:
		lines.append("Granted permissions: " + ", ".join(sorted(snapshot.granted_scopes)))
	if snapshot.pending_operation_label:
		lines.append(f"Pending operation: {snapshot.pending_operation_label}")
	if snapshot.message:
		lines.append(f"Details: {snapshot.message}")
	return "\n".join(lines)
