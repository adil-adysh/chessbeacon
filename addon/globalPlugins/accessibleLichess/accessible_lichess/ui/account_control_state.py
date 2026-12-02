from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AccountControlState:
	username: str | None = None
	connecting: bool = False
	disconnecting: bool = False
	message: str | None = None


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
