"""Native accessible wx dialogs for managing and downloading chess engines."""

from __future__ import annotations

from collections.abc import Callable

import wx

from ..application.engine_manager import EngineManagerController, EngineManagerSnapshot, EngineOperationError
from ..engine.models import EngineInstallation, EngineRelease, EngineRole, ReleaseAsset
from ..presentation.engine_manager_view import (
	available_actions_for_selection,
	format_engine_info,
	format_host_summary,
	format_installed_engine_item,
	format_release_announcement,
	format_release_details,
)
from .accessibility import name_field
from .dialog_lifecycle import is_window_alive
from .engine_configuration_dialog import EngineConfigurationDialog
from .engine_preferences_dialog import EnginePreferencesDialog


class DownloadEngineDialog(wx.Dialog):
	"""Accessible browser for downloadable engine providers and releases."""

	def __init__(
		self,
		parent: wx.Window,
		controller: EngineManagerController,
		announce: Callable[[str], None],
	) -> None:
		super().__init__(parent, title="Download Chess Engine", size=(560, 520))
		self._controller = controller
		self._announce = announce
		self._releases: tuple[EngineRelease, ...] = ()
		self._assets: tuple[ReleaseAsset, ...] = ()
		self._unsubscribe: Callable[[], None] | None = None

		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.VERTICAL)

		provider_label = "Available engine provider"
		layout.Add(wx.StaticText(panel, label=provider_label), 0, wx.LEFT | wx.TOP | wx.RIGHT, 10)
		providers = controller.catalogue.providers()
		self._providers = providers
		self.provider_choice = wx.Choice(
			panel,
			choices=[f"{p.display_name} — {p.description}" for p in providers],
			name=provider_label,
		)
		name_field(self.provider_choice, provider_label)
		if providers:
			self.provider_choice.SetSelection(0)
		self.provider_choice.Bind(wx.EVT_CHOICE, lambda _e: self._load_provider_releases())
		layout.Add(self.provider_choice, 0, wx.ALL | wx.EXPAND, 10)

		version_label = "Release version"
		layout.Add(wx.StaticText(panel, label=version_label), 0, wx.LEFT | wx.RIGHT, 10)
		self.release_choice = wx.Choice(panel, choices=[], name=version_label)
		name_field(self.release_choice, version_label)
		self.release_choice.Bind(wx.EVT_CHOICE, lambda _e: self._on_release_selected())
		layout.Add(self.release_choice, 0, wx.ALL | wx.EXPAND, 10)

		asset_label = "Compatible build"
		layout.Add(wx.StaticText(panel, label=asset_label), 0, wx.LEFT | wx.RIGHT, 10)
		self.asset_choice = wx.Choice(panel, choices=[], name=asset_label)
		name_field(self.asset_choice, asset_label)
		self.asset_choice.Bind(wx.EVT_CHOICE, lambda _e: self._refresh_details())
		layout.Add(self.asset_choice, 0, wx.ALL | wx.EXPAND, 10)

		self.details_text = wx.TextCtrl(
			panel,
			style=wx.TE_MULTILINE | wx.TE_READONLY,
			size=(-1, 150),
			name="Release details",
		)
		name_field(self.details_text, "Release details")
		layout.Add(self.details_text, 1, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.download_button = wx.Button(panel, label="Download and install")
		self.download_button.Bind(wx.EVT_BUTTON, self._on_download_clicked)
		self.refresh_button = wx.Button(panel, label="Refresh releases")
		self.refresh_button.Bind(wx.EVT_BUTTON, self._on_refresh_clicked)
		self.back_button = wx.Button(panel, wx.ID_CANCEL, label="Back")
		buttons.Add(self.download_button, 0, wx.RIGHT, 8)
		buttons.Add(self.refresh_button, 0, wx.RIGHT, 8)
		buttons.Add(self.back_button, 0)
		layout.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, 10)

		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizer(outer)

		self._unsubscribe = controller.subscribe(self._on_controller_update)
		self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)
		self._load_provider_releases()
		wx.CallAfter(self.provider_choice.SetFocus)

	def _on_destroy(self, event: wx.WindowDestroyEvent) -> None:
		if event.GetEventObject() is self and self._unsubscribe is not None:
			self._unsubscribe()
			self._unsubscribe = None
		event.Skip()

	def _current_provider(self):
		idx = self.provider_choice.GetSelection()
		if idx == wx.NOT_FOUND or idx >= len(self._providers):
			return None
		return self._providers[idx]

	def _load_provider_releases(self) -> None:
		provider = self._current_provider()
		if provider is None:
			return
		snap = self._controller.catalogue.cached_releases(provider.provider_id)
		self._releases = snap.releases
		self.release_choice.SetItems([r.display_name for r in self._releases])
		if self._releases:
			self.release_choice.SetSelection(0)
			self._on_release_selected()
		else:
			self._assets = ()
			self.asset_choice.SetItems([])
			self.details_text.SetValue(
				"No release metadata is cached yet. Activate Refresh releases to fetch official releases."
			)
			self.download_button.Enable(False)

	def _on_release_selected(self) -> None:
		provider = self._current_provider()
		idx = self.release_choice.GetSelection()
		if provider is None or idx == wx.NOT_FOUND or idx >= len(self._releases):
			self._assets = ()
			self.asset_choice.SetItems([])
			self.download_button.Enable(False)
			return
		release = self._releases[idx]
		self._assets = provider.compatible_assets(release, self._controller.host)
		self.asset_choice.SetItems([f"{a.build_variant} ({a.architecture})" for a in self._assets])
		if self._assets:
			self.asset_choice.SetSelection(0)
		self._refresh_details()

	def _refresh_details(self) -> None:
		provider = self._current_provider()
		r_idx = self.release_choice.GetSelection()
		if provider is None or r_idx == wx.NOT_FOUND or r_idx >= len(self._releases):
			self.download_button.Enable(False)
			return
		release = self._releases[r_idx]
		a_idx = self.asset_choice.GetSelection()
		asset = self._assets[a_idx] if a_idx != wx.NOT_FOUND and a_idx < len(self._assets) else None
		already = False
		install_dir = str(
			self._controller.registry.managed_install_dir(
				provider.provider_id,
				release.version,
				asset.build_variant if asset else "default",
			)
		)
		if asset is not None:
			already = (
				self._controller.registry.find_managed_release(
					provider.provider_id,
					release.release_tag,
					asset.build_variant,
				)
				is not None
			)
		details = format_release_details(
			release,
			asset,
			install_dir=install_dir,
			already_installed=already,
			explanation=provider.explain_asset_selection(asset, self._controller.host),
		)
		self.details_text.SetValue(details)
		op_active = self._controller.snapshot().operation.active
		self.download_button.Enable(asset is not None and not already and not op_active)
		self._announce(format_release_announcement(release, asset))

	def _on_controller_update(self, _snapshot: EngineManagerSnapshot) -> None:
		def apply() -> None:
			if not is_window_alive(self):
				return
			self._load_provider_releases()

		wx.CallAfter(apply)

	def _on_refresh_clicked(self, _event: wx.CommandEvent) -> None:
		provider = self._current_provider()
		if provider is None:
			return
		try:
			self._controller.start_refresh_catalogue(
				provider.provider_id,
				on_complete=lambda _res, err: wx.CallAfter(self._on_refresh_done, err),
			)
		except RuntimeError as error:
			self._announce(str(error))

	def _on_refresh_done(self, error: EngineOperationError | None) -> None:
		if not is_window_alive(self):
			return
		if error is not None:
			self._announce(str(error))
			return
		self._load_provider_releases()

	def _on_download_clicked(self, _event: wx.CommandEvent) -> None:
		provider = self._current_provider()
		r_idx = self.release_choice.GetSelection()
		a_idx = self.asset_choice.GetSelection()
		if provider is None or r_idx == wx.NOT_FOUND or a_idx == wx.NOT_FOUND:
			return
		release = self._releases[r_idx]
		asset = self._assets[a_idx]
		try:
			self._controller.start_install(provider.provider_id, release, asset)
		except (RuntimeError, ValueError) as error:
			self._announce(str(error))
			return
		self.EndModal(wx.ID_OK)


class EngineManagerDialog(wx.Dialog):
	"""Dedicated native wx dialog for the Chess Engines main-menu activity."""

	def __init__(
		self,
		parent: wx.Window,
		controller: EngineManagerController,
		*,
		on_back: Callable[[], None],
		announce: Callable[[str], None],
		on_destroy: Callable[[wx.Window], None] | None = None,
		active_analysis_ids: Callable[[], tuple[str, ...]] | None = None,
		active_opponent_ids: Callable[[], tuple[str, ...]] | None = None,
		cancel_active_analysis: Callable[[], None] | None = None,
	) -> None:
		super().__init__(parent, title="ChessBeacon — Chess Engines", size=(640, 560))
		self._controller = controller
		self._on_back = on_back
		self._announce = announce
		self._on_destroy_callback = on_destroy
		self._active_analysis_ids = active_analysis_ids or (lambda: ())
		self._active_opponent_ids = active_opponent_ids or (lambda: ())
		self._cancel_active_analysis = cancel_active_analysis
		self._closing = False
		self._last_spoken_status = ""
		self._last_prompted_default_id: str | None = None
		self._installations: tuple[EngineInstallation, ...] = ()

		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.VERTICAL)

		heading = wx.StaticText(
			panel,
			label=f"Manage installed UCI chess engines ({format_host_summary(controller.host)}).",
		)
		heading.SetName("Chess engines overview")
		layout.Add(heading, 0, wx.ALL | wx.EXPAND, 10)

		list_label = "Installed engines"
		layout.Add(wx.StaticText(panel, label=list_label), 0, wx.LEFT | wx.RIGHT, 10)
		self.engine_list = wx.ListBox(panel, style=wx.LB_SINGLE, name=list_label)
		name_field(self.engine_list, list_label)
		self.engine_list.Bind(wx.EVT_LISTBOX, lambda _e: self._update_action_states())
		layout.Add(self.engine_list, 1, wx.ALL | wx.EXPAND, 10)

		self.status_text = wx.StaticText(panel, label="Ready.")
		self.status_text.SetName("Engine manager status")
		layout.Add(self.status_text, 0, wx.LEFT | wx.RIGHT | wx.EXPAND, 10)

		self.progress_gauge = wx.Gauge(panel, range=100)
		self.progress_gauge.SetName("Download and installation progress")
		self.progress_gauge.Hide()
		layout.Add(self.progress_gauge, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 10)

		grid = wx.FlexGridSizer(rows=0, cols=3, vgap=6, hgap=8)
		self.download_button = self._add_button(panel, grid, "Download an engine…", self._on_download)
		self.add_existing_button = self._add_button(panel, grid, "Add existing engine…", self._on_add_existing)
		self.configure_button = self._add_button(panel, grid, "Configure selected engine…", self._on_configure)
		self.analysis_preferences_button = self._add_button(
			panel, grid, "Analysis preferences…", self._on_analysis_preferences
		)
		self.default_analysis_button = self._add_button(
			panel, grid, "Set as default analysis engine", lambda _e: self._on_set_default(EngineRole.ANALYSIS)
		)
		self.default_opponent_button = self._add_button(
			panel, grid, "Set as default opponent engine", lambda _e: self._on_set_default(EngineRole.OPPONENT)
		)
		self.test_button = self._add_button(panel, grid, "Test selected engine", self._on_test)
		self.check_updates_button = self._add_button(panel, grid, "Check for updates", self._on_check_updates)
		self.update_button = self._add_button(panel, grid, "Update selected engine", self._on_update)
		self.remove_button = self._add_button(panel, grid, "Remove selected engine", self._on_remove)
		self.info_button = self._add_button(panel, grid, "Engine information", self._on_info)
		self.cancel_op_button = self._add_button(panel, grid, "Cancel download", self._on_cancel_op)
		self.back_button = self._add_button(panel, grid, "Back", lambda _e: self._back())
		layout.Add(grid, 0, wx.ALL | wx.EXPAND, 10)

		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizer(outer)

		self._unsubscribe = controller.subscribe(self._on_snapshot)
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)

		self._apply_snapshot(controller.snapshot(), speak=False)

	@staticmethod
	def _add_button(parent: wx.Window, sizer: wx.Sizer, label: str, handler: Callable[[wx.CommandEvent], None]) -> wx.Button:
		btn = wx.Button(parent, label=label)
		btn.Bind(wx.EVT_BUTTON, handler)
		sizer.Add(btn, 0, wx.EXPAND)
		return btn

	def show(self) -> None:
		self._apply_snapshot(self._controller.snapshot(), speak=False)
		self.Show()
		self.Raise()

	def hide(self) -> None:
		self.Hide()

	def focus(self) -> None:
		self.engine_list.SetFocus()

	def _selected_installation(self) -> EngineInstallation | None:
		idx = self.engine_list.GetSelection()
		if idx == wx.NOT_FOUND or idx >= len(self._installations):
			return None
		return self._installations[idx]

	def _on_snapshot(self, snapshot: EngineManagerSnapshot) -> None:
		wx.CallAfter(self._apply_snapshot_safe, snapshot)

	def _apply_snapshot_safe(self, snapshot: EngineManagerSnapshot) -> None:
		if self._closing or not is_window_alive(self):
			return
		self._apply_snapshot(snapshot, speak=True)

	def _apply_snapshot(self, snapshot: EngineManagerSnapshot, *, speak: bool) -> None:
		prev_id = self._selected_installation().installation_id if self._selected_installation() else None
		self._installations = snapshot.installations
		labels = [
			format_installed_engine_item(
				inst,
				default_analysis_id=snapshot.default_analysis_id,
				default_opponent_id=snapshot.default_opponent_id,
			)
			for inst in self._installations
		]
		self.engine_list.SetItems(labels)
		if self._installations:
			target_id = prev_id or snapshot.last_installed_id or snapshot.default_analysis_id
			index = 0
			for i, inst in enumerate(self._installations):
				if inst.installation_id == target_id:
					index = i
					break
			self.engine_list.SetSelection(index)

		op = snapshot.operation
		status_msg = op.message or (
			"No engines installed yet. Download Stockfish or add an existing UCI engine."
			if not self._installations
			else "Ready."
		)
		self.status_text.SetLabel(status_msg)
		if op.active:
			self.progress_gauge.Show()
			if op.percent is not None:
				self.progress_gauge.SetValue(max(0, min(100, op.percent)))
			else:
				self.progress_gauge.Pulse()
		else:
			self.progress_gauge.Hide()
		self.Layout()

		if speak and status_msg and status_msg != self._last_spoken_status:
			self._last_spoken_status = status_msg
			self._announce(status_msg)

		self._update_action_states(snapshot)
		if speak:
			self._maybe_offer_first_default(snapshot)

	def _maybe_offer_first_default(self, snapshot: EngineManagerSnapshot) -> None:
		if (
			len(snapshot.installations) == 1
			and snapshot.default_analysis_id is None
			and snapshot.default_opponent_id is None
			and not snapshot.operation.active
		):
			only = snapshot.installations[0]
			if self._last_prompted_default_id == only.installation_id:
				return
			self._last_prompted_default_id = only.installation_id
			dlg = wx.MessageDialog(
				self,
				f"{only.display_name} is ready. Set it as your default analysis and opponent engine?",
				"Set Default Engine",
				wx.YES_NO | wx.ICON_QUESTION,
			)
			try:
				if dlg.ShowModal() == wx.ID_YES:
					self._controller.set_default(only.installation_id, EngineRole.ANALYSIS)
					self._controller.set_default(only.installation_id, EngineRole.OPPONENT)
					self._announce(f"{only.display_name} set as default analysis and opponent engine.")
			finally:
				dlg.Destroy()

	def _update_action_states(self, snapshot: EngineManagerSnapshot | None = None) -> None:
		snap = snapshot or self._controller.snapshot()
		selected = self._selected_installation()
		update_available = False
		if selected is not None and selected.managed:
			try:
				update_available = self._controller.check_update_sync(selected.installation_id).update_available
			except ValueError:
				update_available = False
		actions = available_actions_for_selection(
			selected,
			operation_active=snap.operation.active,
			default_analysis_id=snap.default_analysis_id,
			default_opponent_id=snap.default_opponent_id,
			update_available=update_available,
		)
		self.download_button.Enable(actions.can_download)
		self.add_existing_button.Enable(actions.can_add_existing)
		self.configure_button.Enable(actions.can_configure)
		self.analysis_preferences_button.Enable(self._controller.selection.settings_store is not None)
		self.default_analysis_button.Enable(actions.can_set_default_analysis)
		self.default_opponent_button.Enable(actions.can_set_default_opponent)
		self.test_button.Enable(actions.can_test)
		self.check_updates_button.Enable(actions.can_check_updates)
		self.update_button.Enable(actions.can_update)
		self.remove_button.Enable(actions.can_remove)
		self.info_button.Enable(actions.can_info)
		self.cancel_op_button.Enable(actions.can_cancel_operation)

	def _on_download(self, _event: wx.CommandEvent) -> None:
		dlg = DownloadEngineDialog(self, self._controller, self._announce)
		try:
			dlg.ShowModal()
		finally:
			dlg.Destroy()
		self.focus()

	def _on_add_existing(self, _event: wx.CommandEvent) -> None:
		picker = wx.FileDialog(
			self,
			message="Choose a UCI chess engine executable",
			wildcard="Executable files (*.exe)|*.exe|All files (*.*)|*.*",
			style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
		)
		try:
			if picker.ShowModal() != wx.ID_OK:
				return
			path = picker.GetPath()
		finally:
			picker.Destroy()
		try:
			self._controller.start_add_external_engine(path)
		except RuntimeError as error:
			self._announce(str(error))

	def _on_configure(self, _event: wx.CommandEvent) -> None:
		selected = self._selected_installation()
		if selected is None:
			return
		profile = self._controller.registry.get_profile(selected.installation_id)
		dlg = EngineConfigurationDialog(
			self,
			selected,
			profile,
			on_save=self._controller.save_profile,
			announce=self._announce,
		)
		try:
			if dlg.ShowModal() == wx.ID_OK:
				self._announce(f"Saved configuration for {selected.display_name}.")
		finally:
			dlg.Destroy()
		self.focus()

	def _on_analysis_preferences(self, _event: wx.CommandEvent) -> None:
		settings = self._controller.selection.settings_store
		if settings is None:
			self._announce("Analysis preferences are unavailable.")
			return
		dlg = EnginePreferencesDialog(self, settings, self._announce)
		try:
			dlg.ShowModal()
		finally:
			dlg.Destroy()
		self._controller.selection.notify_changed()
		self.focus()

	def _on_set_default(self, role: EngineRole) -> None:
		selected = self._selected_installation()
		if selected is None:
			return
		self._controller.set_default(selected.installation_id, role)
		label = "analysis" if role is EngineRole.ANALYSIS else "opponent"
		self._announce(f"{selected.display_name} set as default {label} engine.")

	def _on_test(self, _event: wx.CommandEvent) -> None:
		selected = self._selected_installation()
		if selected is None:
			return
		try:
			self._controller.start_test_engine(selected.installation_id)
		except (RuntimeError, ValueError) as error:
			self._announce(str(error))

	def _on_check_updates(self, _event: wx.CommandEvent) -> None:
		selected = self._selected_installation()
		if selected is None or not selected.provider_id:
			return
		try:
			self._controller.start_refresh_catalogue(
				selected.provider_id,
				on_complete=lambda _res, err: wx.CallAfter(self._after_update_check, selected.installation_id, err),
			)
		except RuntimeError as error:
			self._announce(str(error))

	def _after_update_check(self, installation_id: str, error: EngineOperationError | None) -> None:
		if self._closing or not is_window_alive(self):
			return
		if error is not None:
			self._announce(str(error))
			return
		try:
			res = self._controller.check_update_sync(installation_id)
		except ValueError as err:
			self._announce(str(err))
			return
		self._announce(res.message)
		self._update_action_states()

	def _on_update(self, _event: wx.CommandEvent) -> None:
		selected = self._selected_installation()
		if selected is None or not selected.provider_id:
			return
		res = self._controller.check_update_sync(selected.installation_id)
		if not res.update_available or res.latest_release is None or res.recommended_asset is None:
			self._announce(res.message)
			return
		dlg = wx.MessageDialog(
			self,
			f"Install {res.latest_release.display_name} alongside {selected.display_name}?",
			"Update Engine",
			wx.YES_NO | wx.ICON_QUESTION,
		)
		try:
			if dlg.ShowModal() != wx.ID_YES:
				return
		finally:
			dlg.Destroy()
		try:
			self._controller.start_install(
				selected.provider_id,
				res.latest_release,
				res.recommended_asset,
			)
		except (RuntimeError, ValueError) as error:
			self._announce(str(error))

	def _on_remove(self, _event: wx.CommandEvent) -> None:
		selected = self._selected_installation()
		if selected is None:
			return
		ownership = (
			"This will delete the managed engine folder installed by ChessBeacon."
			if selected.managed
			else "This will remove the registration only. Your external executable file will not be deleted."
		)
		dlg = wx.MessageDialog(
			self,
			f"Remove {selected.display_name}? {ownership}",
			"Remove Engine",
			wx.YES_NO | wx.ICON_QUESTION,
		)
		try:
			if dlg.ShowModal() != wx.ID_YES:
				return
		finally:
			dlg.Destroy()
		try:
			self._controller.remove_engine(
				selected.installation_id,
				active_analysis_ids=self._active_analysis_ids(),
				active_opponent_ids=self._active_opponent_ids(),
				cancel_active_analysis=self._cancel_active_analysis,
			)
			self._announce(f"Removed {selected.display_name}.")
		except (RuntimeError, ValueError) as error:
			self._announce(str(error))

	def _on_info(self, _event: wx.CommandEvent) -> None:
		selected = self._selected_installation()
		if selected is None:
			return
		snap = self._controller.snapshot()
		info = format_engine_info(
			selected,
			is_default_analysis=selected.installation_id == snap.default_analysis_id,
			is_default_opponent=selected.installation_id == snap.default_opponent_id,
		)
		dlg = wx.MessageDialog(self, info, f"{selected.display_name} — Information", wx.OK)
		try:
			dlg.ShowModal()
		finally:
			dlg.Destroy()

	def _on_cancel_op(self, _event: wx.CommandEvent) -> None:
		if self._controller.cancel_operation():
			self._announce("Cancelling download.")

	def _back(self) -> None:
		self._on_back()

	def _on_key(self, event: wx.KeyEvent) -> None:
		if event.GetKeyCode() == wx.WXK_ESCAPE:
			self._back()
			return
		event.Skip()

	def prepare_for_shutdown(self) -> None:
		self._closing = True
		if self._unsubscribe is not None:
			self._unsubscribe()
			self._unsubscribe = None

	def _on_close(self, event: wx.CloseEvent) -> None:
		if event.CanVeto():
			event.Veto()
			self._back()
			return
		self._closing = True
		self.Destroy()

	def _on_destroy(self, event: wx.WindowDestroyEvent) -> None:
		if event.GetEventObject() is self:
			self._closing = True
			if self._unsubscribe is not None:
				self._unsubscribe()
				self._unsubscribe = None
			if self._on_destroy_callback is not None:
				self._on_destroy_callback(self)
		event.Skip()
