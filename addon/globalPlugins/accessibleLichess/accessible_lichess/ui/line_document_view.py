"""Present a move document or read-only text document from any workspace."""

from __future__ import annotations

import inspect
from collections.abc import Callable

from ..application.line_document import MoveDocument
from ..application.text_document import ReadOnlyTextDocument
from ..presentation.line_document import render_move_document_notation, render_move_document_text
from ..presentation.move_speech import Verbosity

MOVE_DOCUMENT_TITLE = "Move list"
MOVE_DOCUMENT_ANNOUNCEMENT = "Move list opened."


def _open_native_viewer(
	parent,
	title: str,
	contents: str,
	*,
	copy_text: str | None = None,
	on_copy: Callable[[str], None] | None = None,
) -> None:
	kwargs: dict[str, object] = {"copy_text": copy_text}
	try:
		if "on_copy" in inspect.signature(show_read_only_document).parameters:
			kwargs["on_copy"] = on_copy
	except (TypeError, ValueError):
		pass
	show_read_only_document(parent, title, contents, **kwargs)


def present_move_document(
	document: MoveDocument,
	announce: Callable[[str], None],
	*,
	title: str = MOVE_DOCUMENT_TITLE,
	parent=None,
	deliver: Callable[[str, str], bool] | None = None,
	verbosity: Verbosity = Verbosity.INTERMEDIATE,
) -> bool:
	"""Open the native move list, falling back to speech when NVDA cannot show it."""
	if not isinstance(document, MoveDocument):
		raise TypeError("A move document is required")
	contents = render_move_document_text(document, verbosity)
	if deliver is None:
		_open_native_viewer(
			parent,
			title,
			contents,
			copy_text=render_move_document_notation(document),
			on_copy=announce,
		)
		return True
	elif not deliver(contents, title):
		announce(contents)
		return False
	announce(MOVE_DOCUMENT_ANNOUNCEMENT)
	return True


def present_text_document(
	document: ReadOnlyTextDocument,
	announce: Callable[[str], None],
	*,
	parent=None,
	deliver: Callable[[str, str], bool] | None = None,
) -> bool:
	"""Open a read-only text document in the shared native viewer, with speech fallback."""
	if not isinstance(document, ReadOnlyTextDocument):
		raise TypeError("A read-only text document is required")
	if deliver is None:
		_open_native_viewer(
			parent,
			document.title,
			document.contents,
			copy_text=document.copy_text,
			on_copy=announce,
		)
		return True
	if not deliver(document.contents, document.title):
		announce(document.contents)
		return False
	announce(f"{document.title} opened.")
	return True


def present_inspection_report(
	report: ReadOnlyTextDocument,
	announce: Callable[[str], None],
	*,
	parent=None,
	deliver: Callable[[str, str], bool] | None = None,
) -> bool:
	"""Compatibility alias for presenting an inspection report in the shared viewer."""
	return present_text_document(report, announce, parent=parent, deliver=deliver)


def show_read_only_document(
	parent,
	title: str,
	contents: str,
	*,
	copy_text: str | None = None,
	on_copy: Callable[[str], None] | None = None,
) -> None:
	"""Native, keyboard-readable text with optional copy-all content."""
	import wx

	prior_focus = wx.Window.FindFocus()
	dialog = wx.Dialog(parent, title=title, size=(650, 480), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
	try:
		container = wx.Panel(dialog) if hasattr(wx, "Panel") else dialog
		layout = wx.BoxSizer(wx.VERTICAL)
		text_style = wx.TE_MULTILINE | wx.TE_READONLY | getattr(wx, "TE_RICH2", 0)
		body = wx.TextCtrl(container, value=contents, style=text_style)
		body.SetName(title)
		body.SetInsertionPoint(0)
		layout.Add(body, 1, wx.EXPAND | wx.ALL, 8)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		copy = wx.Button(container, label="&Copy all")
		if hasattr(copy, "SetName"):
			copy.SetName("Copy all")
		close = wx.Button(container, wx.ID_CANCEL, "&Close")
		if hasattr(close, "SetName"):
			close.SetName("Close")

		def focus_document_start(_event=None) -> None:
			body.SetInsertionPoint(0)
			if hasattr(body, "ShowPosition"):
				body.ShowPosition(0)
			body.SetFocus()

		def copy_all(_event) -> None:
			if wx.TheClipboard.Open():
				try:
					wx.TheClipboard.SetData(wx.TextDataObject(copy_text if copy_text is not None else contents))
				finally:
					wx.TheClipboard.Close()
				if on_copy is not None:
					on_copy("Copied to clipboard.")
			elif on_copy is not None:
				on_copy("Could not open clipboard.")

		def on_char_hook(event: wx.KeyEvent) -> None:
			if (
				event.GetKeyCode() == wx.WXK_ESCAPE
				and not (event.ControlDown() or event.AltDown() or event.ShiftDown())
			):
				dialog.EndModal(wx.ID_CANCEL)
				return
			event.Skip()

		copy.Bind(wx.EVT_BUTTON, copy_all)
		dialog.SetEscapeId(wx.ID_CANCEL)
		dialog.Bind(wx.EVT_CHAR_HOOK, on_char_hook)
		init_event = getattr(wx, "EVT_INIT_DIALOG", None)
		if init_event is not None:
			dialog.Bind(init_event, focus_document_start)
		buttons.Add(copy, 0, wx.RIGHT, 8)
		buttons.Add(close)
		layout.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, 8)
		container.SetSizer(layout)
		if container is not dialog:
			outer = wx.BoxSizer(wx.VERTICAL)
			outer.Add(container, 1, wx.EXPAND)
			dialog.SetSizer(outer)
		body.SetFocus()
		if hasattr(wx, "CallAfter"):
			wx.CallAfter(focus_document_start)
		dialog.ShowModal()
	finally:
		dialog.Destroy()
		if prior_focus is not None:
			try:
				prior_focus.SetFocus()
			except RuntimeError:
				pass
