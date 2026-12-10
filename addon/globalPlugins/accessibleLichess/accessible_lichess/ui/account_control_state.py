from __future__ import annotations

from dataclasses import dataclass

from ..application.lichess_platform import AccountAuthStatus, AccountStateSnapshot


@dataclass(frozen=True)
class AccountControlState:
	username: str | None = None
	connecting: bool = False
	disconnecting: bool = False
	message: str | None = None


def account_control_state_from_snapshot(snapshot: AccountStateSnapshot) -> AccountControlState:
	"""Project an AccountStateSnapshot into AccountControlState for existing adapters."""
	if snapshot.status in {AccountAuthStatus.AUTHORIZING, AccountAuthStatus.RESTORING}:
		return AccountControlState(
			username=snapshot.username,
			connecting=True,
			message=snapshot.message,
		)
	if snapshot.status is AccountAuthStatus.DISCONNECTING:
		return AccountControlState(
			username=snapshot.username,
			disconnecting=True,
			message=snapshot.message,
		)
	if snapshot.status is AccountAuthStatus.VERIFIED:
		return AccountControlState(username=snapshot.username, message=snapshot.message)
	if snapshot.status is AccountAuthStatus.TEMPORARILY_UNAVAILABLE:
		return AccountControlState(
			username=snapshot.username,
			message=snapshot.message or "Lichess verification temporarily unavailable.",
		)
	return AccountControlState(username=None, message=snapshot.message)


@dataclass(frozen=True)
class AccountControlPresentation:
	status: str
	connect_label: str
	disconnect_label: str
	connect_enabled: bool
	disconnect_enabled: bool


def account_control_presentation(state: AccountControlState) -> AccountControlPresentation:
	if state.connecting:
		return AccountControlPresentation(
			"Connecting to Lichess…",
			"Connecting…",
			"Disconnect and log out",
			False,
			False,
		)
	if state.disconnecting:
		return AccountControlPresentation(
			"Disconnecting from Lichess…",
			"Connect account",
			"Disconnecting…",
			False,
			False,
		)
	if state.username:
		return AccountControlPresentation(
			f"Connected as {state.username}",
			"Connect account",
			"Disconnect and log out",
			False,
			True,
		)
	return AccountControlPresentation(
		state.message or "Not connected",
		"Connect account",
		"Disconnect and log out",
		True,
		False,
	)
