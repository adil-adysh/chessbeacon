from __future__ import annotations

import sys
from pathlib import Path

_PKG_ROOT = Path(__file__).resolve().parents[2] / "addon" / "globalPlugins" / "accessibleLichess"
for _path in (str(_PKG_ROOT / "vendor"), str(_PKG_ROOT)):
	if _path not in sys.path:
		sys.path.insert(0, _path)

from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

_ensure_fake_wx_and_nvda()

from accessible_lichess.ui import spectator_dialogs


def _game_dialog():
	return spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)


def test_the_watch_game_dialog_builds_its_own_spectator_stream() -> None:
	"""Opening a non-broadcast game must not reach into the browser dialog.

	``WatchGameDialog.__init__`` calls ``self._create_spectator_stream`` for a
	Lichess game; the helper used to live only on ``WatchLiveDialog``, so the
	constructor raised ``AttributeError`` and the game window never opened.
	"""
	assert "_create_spectator_stream" in vars(spectator_dialogs.WatchGameDialog)

	dialog = _game_dialog()
	session = object()
	dialog.session = session
	dialog._client = object()
	created: list[tuple] = []

	def factory(received_session, game_id):
		created.append((received_session, game_id))
		return "async-stream"

	dialog._spectator_stream_factory = factory
	assert dialog._create_spectator_stream("KZhwFyVX") == "async-stream"
	assert created == [(session, "KZhwFyVX")]


def test_without_a_factory_the_game_dialog_uses_the_thread_stream(monkeypatch) -> None:
	dialog = _game_dialog()
	session = object()
	client = object()
	dialog.session = session
	dialog._client = client
	dialog._spectator_stream_factory = None
	calls: list[tuple] = []
	monkeypatch.setattr(
		spectator_dialogs,
		"SpectatorStreamService",
		lambda received_client, received_session, game_id: calls.append(
			(received_client, received_session, game_id)
		)
		or "thread-stream",
	)

	assert dialog._create_spectator_stream("KZhwFyVX") == "thread-stream"
	assert calls == [(client, session, "KZhwFyVX")]


def test_the_browser_dialog_does_not_need_the_game_stream_helper() -> None:
	assert "_EngineOptionsSource" in [base.__name__ for base in spectator_dialogs.WatchLiveDialog.__mro__]
	assert not hasattr(spectator_dialogs.WatchLiveDialog, "_create_spectator_stream"), (
		"the stream helper belongs to the dialog that owns the stream"
	)
