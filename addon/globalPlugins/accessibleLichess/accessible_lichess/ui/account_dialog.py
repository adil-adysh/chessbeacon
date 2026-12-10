"""Centralized native Lichess Account management dialog."""

from __future__ import annotations

from uuid import uuid4

import wx

from ..application.lichess_platform import (
	AccountAuthStatus,
	AccountPort,
	AccountStateSnapshot,
)
from ..presentation.account_status import (
	format_account_details_text,
	format_account_summary_label,
)
from ..presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
	SpeechCoordinator,
	SpeechEvent,
)
from .dialog_lifecycle import dismiss_dialog
from .focus import focus_if_available
from .nvda_speech import deliver_speech_message


class LichessAccountDialog(wx.Dialog):
	"""Manage centralized Lichess sign-in, verification retry, cancellation, and sign-out."""

	def __init__(
		self,
		parent: wx.Window,
		account_port: AccountPort,
		speech: SpeechCoordinator | None = None,
	) -> None:
		super().__init__(parent, title="ChessBeacon — Lichess Account", size=(620, 400))
		self._account = account_port
		self._speech = speech or SpeechCoordinator()
		self._speech_session_id = f"lichess-account-{uuid4().hex}"
		self._speech.set_foreground_session(self._speech_session_id)
		self._closing = False

		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.VERTICAL)
		heading = wx.StaticText(panel, label="Manage your ChessBeacon Lichess connection")
		heading.SetName("Lichess account management")
		layout.Add(heading, 0, wx.ALL | wx.EXPAND, 12)

		self.status_label = wx.StaticText(panel, label="")
		self.status_label.SetName("Lichess account status")
		layout.Add(self.status_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 12)

		self.details = wx.TextCtrl(
			panel,
			style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2,
		)
		self.details.SetName("Lichess account details")
		layout.Add(self.details, 1, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 12)

		buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.sign_in_button = wx.Button(panel, label="Sign in with browser")
		self.sign_in_button.SetName("Sign in to Lichess using your browser")
		self.sign_in_button.Bind(wx.EVT_BUTTON, lambda _event: self._on_sign_in())
		buttons.Add(self.sign_in_button, 0, wx.RIGHT, 8)

		self.retry_button = wx.Button(panel, label="Retry verification")
		self.retry_button.SetName("Retry verifying your saved Lichess account")
		self.retry_button.Bind(wx.EVT_BUTTON, lambda _event: self._on_retry_verify())
		buttons.Add(self.retry_button, 0, wx.RIGHT, 8)

		self.cancel_button = wx.Button(panel, label="Cancel sign-in")
		self.cancel_button.SetName("Cancel the pending browser sign-in")
		self.cancel_button.Bind(wx.EVT_BUTTON, lambda _event: self._on_cancel_sign_in())
		buttons.Add(self.cancel_button, 0, wx.RIGHT, 8)

		self.sign_out_button = wx.Button(panel, label="Sign out and revoke")
		self.sign_out_button.SetName("Sign out from Lichess and revoke access")
		self.sign_out_button.Bind(wx.EVT_BUTTON, lambda _event: self._on_sign_out())
		buttons.Add(self.sign_out_button, 0, wx.RIGHT, 8)

		self.close_button = wx.Button(panel, wx.ID_CANCEL, label="Main menu")
		self.close_button.SetName("Return to the ChessBeacon main menu")
		self.close_button.Bind(wx.EVT_BUTTON, lambda _event: self._dismiss())
		buttons.Add(self.close_button)

		layout.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, 12)
		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizer(outer)

		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)

		self._unsubscribe = self._account.subscribe(self._on_account_snapshot)
		self._apply_snapshot(self._account.state(), announce=False)
		wx.CallAfter(self._focus_primary_action)

	def _focus_primary_action(self) -> None:
		if self._closing:
			return
		for control in (
			self.sign_in_button,
			self.retry_button,
			self.cancel_button,
			self.sign_out_button,
			self.close_button,
		):
			if control.IsShown() and control.IsEnabled():
				focus_if_available(control)
				return

	def _on_account_snapshot(self, snapshot: AccountStateSnapshot) -> None:
		if self._closing:
			return
		wx.CallAfter(self._apply_snapshot, snapshot, True)

	def _apply_snapshot(self, snapshot: AccountStateSnapshot, announce: bool = True) -> None:
		if self._closing:
			return
		focused = self.FindFocus()
		self.status_label.SetLabel(format_account_summary_label(snapshot))
		self.details.SetValue(format_account_details_text(snapshot))

		can_sign_in = snapshot.status in {
			AccountAuthStatus.SIGNED_OUT,
			AccountAuthStatus.REVOKED_OR_INVALID,
			AccountAuthStatus.MISSING_PERMISSIONS,
		}
		can_retry = snapshot.status is AccountAuthStatus.TEMPORARILY_UNAVAILABLE
		can_cancel = snapshot.status is AccountAuthStatus.AUTHORIZING
		can_sign_out = snapshot.status in {
			AccountAuthStatus.VERIFIED,
			AccountAuthStatus.TEMPORARILY_UNAVAILABLE,
			AccountAuthStatus.MISSING_PERMISSIONS,
		}

		self.sign_in_button.Show(can_sign_in or snapshot.status is AccountAuthStatus.RESTORING)
		self.sign_in_button.Enable(can_sign_in)
		self.retry_button.Show(can_retry)
		self.retry_button.Enable(can_retry)
		self.cancel_button.Show(can_cancel)
		self.cancel_button.Enable(can_cancel)
		self.sign_out_button.Show(can_sign_out or snapshot.status is AccountAuthStatus.DISCONNECTING)
		self.sign_out_button.Enable(can_sign_out)
		self.Layout()

		if focused is not None and (not focused.IsShown() or not focused.IsEnabled()):
			self._focus_primary_action()

		if announce:
			self._announce(format_account_summary_label(snapshot))

	def _on_sign_in(self) -> None:
		self._announce("Opening Lichess sign-in in your browser.")
		self._account.sign_in(
			on_failure=lambda msg: wx.CallAfter(self._announce, f"Could not sign in to Lichess. {msg}"),
		)

	def _on_retry_verify(self) -> None:
		self._announce("Retrying Lichess account verification.")
		self._account.restore_saved_account_async()

	def _on_cancel_sign_in(self) -> None:
		self._account.cancel_sign_in()
		self._announce("Lichess sign-in canceled.")

	def _on_sign_out(self) -> None:
		def completed(ok: bool, message: str | None) -> None:
			if self._closing:
				return
			if not ok:
				self._announce(message or "Could not sign out right now.")
			elif message:
				self._announce(f"Signed out on this device. {message}")
			else:
				self._announce("Signed out from Lichess and revoked the access token.")

		self._account.sign_out(on_complete=lambda ok, msg: wx.CallAfter(completed, ok, msg))

	def _announce(self, message: str) -> None:
		if self._closing or not message:
			return
		self._speech.announce(
			SpeechEvent(
				message,
				AnnouncementCategory.APPLICATION_STATE,
				AnnouncementPriority.NORMAL,
				"lichess-account",
				session_id=self._speech_session_id,
			),
			lambda text: deliver_speech_message(text, AnnouncementPriority.NORMAL),
		)

	def _on_key(self, event: wx.KeyEvent) -> None:
		if event.GetKeyCode() == wx.WXK_ESCAPE:
			self._dismiss()
		else:
			event.Skip()

	def _dismiss(self) -> None:
		self._begin_close()
		dismiss_dialog(self, wx.ID_CANCEL)

	def _begin_close(self) -> None:
		if self._closing:
			return
		self._closing = True
		self._unsubscribe()

	def _on_close(self, event: wx.CloseEvent) -> None:
		self._begin_close()
		if self.IsModal():
			self.EndModal(wx.ID_CANCEL)
		else:
			self.Destroy()

	def prepare_for_shutdown(self) -> None:
		"""Stop owned work; NVDA ends the modal loop during exit."""
		self._begin_close()

	def close_for_shutdown(self) -> None:
		self._begin_close()
		dismiss_dialog(self, wx.ID_CANCEL)
