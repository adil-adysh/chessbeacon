"""Native accessible dialog for per-engine UCI configuration and presets."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import wx

from ..engine.configuration import EngineConfigurationError
from ..engine.models import (
	EngineInstallation,
	EngineOptionKind,
	EngineOptionSpec,
	EnginePreset,
	EngineProfile,
)
from ..engine.profiles import (
	apply_preset_to_profile,
	reset_profile_to_engine_defaults,
	reset_profile_to_recommended,
	validate_uci_option_value,
)
from ..engine.settings import EngineSettingsSnapshot, EngineSettingsStore
from .accessibility import name_field


class EngineConfigurationDialog(wx.Dialog):
	"""Configure per-engine resources, presets and advertised UCI options."""

	def __init__(
		self,
		parent: wx.Window,
		installation: EngineInstallation,
		profile: EngineProfile,
		*,
		on_save: Callable[[EngineProfile], None],
		settings_store: EngineSettingsStore | None = None,
		announce: Callable[[str], None] | None = None,
	) -> None:
		super().__init__(
			parent,
			title=f"Configure Engine — {installation.display_name}",
			size=(560, 620),
		)
		self._installation = installation
		self._profile = profile
		self._on_save = on_save
		self._settings_store = settings_store
		self._announce = announce or (lambda _msg: None)
		self._advanced_controls: dict[str, tuple[EngineOptionSpec, wx.Window]] = {}

		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.VERTICAL)

		intro = wx.StaticText(
			panel,
			label=(
				f"Configuring {installation.display_name}. Threads, Hash memory and search limits "
				"affect performance and system resource usage."
			),
		)
		intro.Wrap(520)
		layout.Add(intro, 0, wx.ALL | wx.EXPAND, 10)

		preset_row = wx.BoxSizer(wx.HORIZONTAL)
		preset_label = "Resource preset"
		preset_row.Add(wx.StaticText(panel, label=preset_label), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
		self.preset_choice = wx.Choice(
			panel,
			choices=["Lightweight", "Balanced", "Performance", "Custom"],
			name=preset_label,
		)
		name_field(self.preset_choice, preset_label)
		self._preset_order = (
			EnginePreset.LIGHTWEIGHT,
			EnginePreset.BALANCED,
			EnginePreset.PERFORMANCE,
			EnginePreset.CUSTOM,
		)
		self.preset_choice.SetSelection(self._preset_order.index(profile.preset))
		self.preset_choice.Bind(wx.EVT_CHOICE, self._on_preset_changed)
		preset_row.Add(self.preset_choice, 0)
		layout.Add(preset_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		basic_box = wx.StaticBoxSizer(wx.VERTICAL, panel, label="Basic engine settings")
		basic_parent = basic_box.GetStaticBox()
		grid = wx.FlexGridSizer(rows=0, cols=2, vgap=6, hgap=10)

		caps = installation.capabilities
		t_spec = caps.option_spec("Threads") if caps else None
		t_min = t_spec.minimum if t_spec and t_spec.minimum is not None else 1
		t_max = t_spec.maximum if t_spec and t_spec.maximum is not None else 128
		t_label = f"Threads ({t_min} to {t_max})"
		grid.Add(wx.StaticText(basic_parent, label=t_label), 0, wx.ALIGN_CENTER_VERTICAL)
		self.threads_ctrl = wx.SpinCtrl(
			basic_parent,
			min=t_min,
			max=t_max,
			initial=max(t_min, min(t_max, profile.threads)),
			name=t_label,
		)
		name_field(self.threads_ctrl, t_label)
		grid.Add(self.threads_ctrl, 0)

		h_spec = caps.option_spec("Hash") if caps else None
		h_min = h_spec.minimum if h_spec and h_spec.minimum is not None else 1
		h_max = h_spec.maximum if h_spec and h_spec.maximum is not None else 65536
		h_label = f"Hash memory in MB ({h_min} to {h_max})"
		grid.Add(wx.StaticText(basic_parent, label=h_label), 0, wx.ALIGN_CENTER_VERTICAL)
		self.hash_ctrl = wx.SpinCtrl(
			basic_parent,
			min=h_min,
			max=h_max,
			initial=max(h_min, min(h_max, profile.hash_mb)),
			name=h_label,
		)
		name_field(self.hash_ctrl, h_label)
		grid.Add(self.hash_ctrl, 0)

		if settings_store is not None:
			snap = settings_store.current()
			opts = snap.options
			for attr, lbl, val, lo, hi in (
				("multipv_ctrl", "Candidate lines (1 to 128)", opts.multipv, 1, 128),
				("time_ctrl", "Analysis time in seconds (1 to 600)", round(opts.time_limit), 1, 600),
				("depth_ctrl", "Analysis depth limit (0 for none, 0 to 256)", opts.depth_limit or 0, 0, 256),
				("nodes_ctrl", "Analysis node limit (0 for none)", opts.node_limit or 0, 0, 100_000_000),
				("pv_ctrl", "Principal variation length (1 to 256)", opts.pv_length, 1, 256),
			):
				grid.Add(wx.StaticText(basic_parent, label=lbl), 0, wx.ALIGN_CENTER_VERTICAL)
				ctrl = wx.SpinCtrl(basic_parent, min=lo, max=hi, initial=max(lo, min(hi, val)), name=lbl)
				name_field(ctrl, lbl)
				setattr(self, attr, ctrl)
				grid.Add(ctrl, 0)

		grid.AddGrowableCol(1, 1)
		basic_box.Add(grid, 0, wx.ALL | wx.EXPAND, 8)
		layout.Add(basic_box, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		adv_specs = self._advanced_option_specs()
		if adv_specs:
			adv_box = wx.StaticBoxSizer(wx.VERTICAL, panel, label="Advanced UCI options")
			adv_scroll = wx.ScrolledWindow(adv_box.GetStaticBox(), style=wx.VSCROLL)
			adv_scroll.SetScrollRate(0, 20)
			adv_grid = wx.FlexGridSizer(rows=0, cols=2, vgap=6, hgap=10)
			saved_uci = profile.uci_options_dict()
			for spec in adv_specs:
				ctrl = self._create_uci_control(adv_scroll, spec, saved_uci.get(spec.name, spec.default))
				if ctrl is None:
					continue
				label_text = self._spec_label(spec)
				adv_grid.Add(wx.StaticText(adv_scroll, label=label_text), 0, wx.ALIGN_CENTER_VERTICAL)
				name_field(ctrl, label_text)
				adv_grid.Add(ctrl, 1, wx.EXPAND)
				self._advanced_controls[spec.name] = (spec, ctrl)
			adv_grid.AddGrowableCol(1, 1)
			adv_scroll.SetSizer(adv_grid)
			adv_box.Add(adv_scroll, 1, wx.ALL | wx.EXPAND, 6)
			layout.Add(adv_box, 1, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
		else:
			note = wx.StaticText(
				panel,
				label=(
					"No additional UCI options have been discovered yet. "
					"Test this engine first to inspect all supported UCI options."
				),
			)
			note.Wrap(520)
			layout.Add(note, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		actions = wx.BoxSizer(wx.HORIZONTAL)
		for lbl, handler in (
			("Reset to recommended defaults", self._on_reset_recommended),
			("Reset to engine defaults", self._on_reset_engine_defaults),
			("Read current configuration", self._on_read_config),
		):
			btn = wx.Button(panel, label=lbl)
			btn.Bind(wx.EVT_BUTTON, handler)
			actions.Add(btn, 0, wx.RIGHT, 6)
		layout.Add(actions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

		bottom = wx.BoxSizer(wx.HORIZONTAL)
		save_btn = wx.Button(panel, wx.ID_OK, label="Save configuration")
		save_btn.Bind(wx.EVT_BUTTON, self._on_save_clicked)
		cancel_btn = wx.Button(panel, wx.ID_CANCEL, label="Cancel")
		bottom.Add(save_btn, 0, wx.RIGHT, 8)
		bottom.Add(cancel_btn, 0)
		layout.Add(bottom, 0, wx.ALL | wx.ALIGN_RIGHT, 10)

		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizer(outer)
		wx.CallAfter(self.preset_choice.SetFocus)

	def _advanced_option_specs(self) -> tuple[EngineOptionSpec, ...]:
		if self._installation.capabilities is None:
			return ()
		return tuple(
			spec
			for spec in self._installation.capabilities.option_specs
			if not spec.managed_by_app and spec.name not in {"Threads", "Hash"}
		)

	@staticmethod
	def _spec_label(spec: EngineOptionSpec) -> str:
		if spec.kind is EngineOptionKind.SPIN and spec.minimum is not None and spec.maximum is not None:
			return f"{spec.name} ({spec.minimum} to {spec.maximum})"
		return spec.name

	def _create_uci_control(
		self,
		parent: wx.Window,
		spec: EngineOptionSpec,
		current_value: object,
	) -> wx.Window | None:
		if spec.kind is EngineOptionKind.CHECK:
			ctrl = wx.CheckBox(parent, label=spec.name)
			ctrl.SetValue(bool(current_value))
			return ctrl
		if spec.kind is EngineOptionKind.SPIN:
			lo = spec.minimum if spec.minimum is not None else -1_000_000
			hi = spec.maximum if spec.maximum is not None else 1_000_000
			val = int(current_value) if isinstance(current_value, int) and not isinstance(current_value, bool) else lo
			return wx.SpinCtrl(parent, min=lo, max=hi, initial=max(lo, min(hi, val)))
		if spec.kind is EngineOptionKind.COMBO:
			choices = list(spec.choices)
			ctrl = wx.Choice(parent, choices=choices)
			text = str(current_value) if current_value is not None else ""
			if text in choices:
				ctrl.SetSelection(choices.index(text))
			elif choices:
				ctrl.SetSelection(0)
			return ctrl
		if spec.kind is EngineOptionKind.STRING:
			return wx.TextCtrl(parent, value=str(current_value or ""))
		if spec.kind is EngineOptionKind.BUTTON:
			btn = wx.Button(parent, label=f"Trigger {spec.name}")
			btn.Bind(
				wx.EVT_BUTTON,
				lambda _e, name=spec.name: self._announce(
					f"{name} is an engine action button and runs when the engine is active."
				),
			)
			return btn
		return None

	def _on_preset_changed(self, _event: wx.CommandEvent) -> None:
		preset = self._preset_order[self.preset_choice.GetSelection()]
		if preset is EnginePreset.CUSTOM:
			return
		updated = apply_preset_to_profile(
			self._profile,
			preset,
			self._installation.capabilities,
		)
		self.threads_ctrl.SetValue(max(self.threads_ctrl.GetMin(), min(self.threads_ctrl.GetMax(), updated.threads)))
		self.hash_ctrl.SetValue(max(self.hash_ctrl.GetMin(), min(self.hash_ctrl.GetMax(), updated.hash_mb)))

	def _on_reset_recommended(self, _event: wx.CommandEvent) -> None:
		rec = reset_profile_to_recommended(
			self._installation.installation_id,
			self._installation.capabilities,
		)
		self._apply_profile_to_controls(rec)
		self._announce("Reset to recommended conservative defaults.")

	def _on_reset_engine_defaults(self, _event: wx.CommandEvent) -> None:
		eng = reset_profile_to_engine_defaults(
			self._installation.installation_id,
			self._installation.capabilities,
		)
		self._apply_profile_to_controls(eng)
		self._announce("Reset to the engine's advertised defaults.")

	def _apply_profile_to_controls(self, profile: EngineProfile) -> None:
		self.preset_choice.SetSelection(self._preset_order.index(profile.preset))
		self.threads_ctrl.SetValue(max(self.threads_ctrl.GetMin(), min(self.threads_ctrl.GetMax(), profile.threads)))
		self.hash_ctrl.SetValue(max(self.hash_ctrl.GetMin(), min(self.hash_ctrl.GetMax(), profile.hash_mb)))
		saved = profile.uci_options_dict()
		for name, (spec, ctrl) in self._advanced_controls.items():
			val = saved.get(name, spec.default)
			if isinstance(ctrl, wx.CheckBox):
				ctrl.SetValue(bool(val))
			elif isinstance(ctrl, wx.SpinCtrl):
				num = int(val) if isinstance(val, int) and not isinstance(val, bool) else ctrl.GetMin()
				ctrl.SetValue(max(ctrl.GetMin(), min(ctrl.GetMax(), num)))
			elif isinstance(ctrl, wx.Choice) and spec.choices:
				text = str(val or "")
				ctrl.SetSelection(spec.choices.index(text) if text in spec.choices else 0)
			elif isinstance(ctrl, wx.TextCtrl):
				ctrl.ChangeValue(str(val or ""))

	def _build_profile_from_controls(self) -> EngineProfile:
		preset = self._preset_order[self.preset_choice.GetSelection()]
		threads = self.threads_ctrl.GetValue()
		hash_mb = self.hash_ctrl.GetValue()
		uci_pairs: list[tuple[str, str | int | bool]] = []
		for name, (spec, ctrl) in self._advanced_controls.items():
			if spec.kind is EngineOptionKind.BUTTON:
				continue
			if isinstance(ctrl, wx.CheckBox):
				raw: object = ctrl.GetValue()
			elif isinstance(ctrl, wx.SpinCtrl):
				raw = ctrl.GetValue()
			elif isinstance(ctrl, wx.Choice):
				sel = ctrl.GetSelection()
				raw = spec.choices[sel] if sel != wx.NOT_FOUND and sel < len(spec.choices) else (spec.default or "")
			elif isinstance(ctrl, wx.TextCtrl):
				raw = ctrl.GetValue()
			else:
				continue
			validated = validate_uci_option_value(spec, raw)
			if validated != spec.default:
				uci_pairs.append((name, validated))
		return EngineProfile(
			installation_id=self._installation.installation_id,
			threads=threads,
			hash_mb=hash_mb,
			preset=preset,
			uci_options=tuple(uci_pairs),
		)

	def _on_read_config(self, _event: wx.CommandEvent) -> None:
		try:
			profile = self._build_profile_from_controls()
		except EngineConfigurationError as error:
			self._announce(str(error))
			return
		extras = f", {len(profile.uci_options)} custom UCI options" if profile.uci_options else ""
		self._announce(
			f"{self._installation.display_name}, {profile.preset.value} preset, "
			f"{profile.threads} threads, {profile.hash_mb} megabytes hash{extras}."
		)

	def _on_save_clicked(self, _event: wx.CommandEvent) -> None:
		try:
			profile = self._build_profile_from_controls()
			if self._settings_store is not None:
				snap = self._settings_store.current()
				depth_val = self.depth_ctrl.GetValue() or None
				nodes_val = self.nodes_ctrl.GetValue() or None
				updated_opts = replace(
					snap.options,
					threads=profile.threads,
					hash_mb=profile.hash_mb,
					multipv=self.multipv_ctrl.GetValue(),
					time_limit=float(self.time_ctrl.GetValue()),
					depth_limit=depth_val,
					node_limit=nodes_val,
					pv_length=self.pv_ctrl.GetValue(),
				)
				self._settings_store.save(
					EngineSettingsSnapshot(
						options=updated_opts,
						exploration_budgets=snap.exploration_budgets,
					)
				)
			self._on_save(profile)
		except (EngineConfigurationError, ValueError) as error:
			self._announce(str(error))
			return
		self.EndModal(wx.ID_OK)
