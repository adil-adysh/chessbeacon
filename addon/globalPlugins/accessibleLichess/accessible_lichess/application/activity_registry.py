"""One authoritative mapping from application activities to cached workspaces.

The NVDA composition root used to keep separate dialog pointers (``_dialog``,
``_review_dialog``, ``_offline_dialog``), duplicate the activity-to-workspace
decision in several places, and rely on each pointer being cleared by the right
callbacks. This registry makes the decision once: activities map to slots, slots
own at most one workspace, and retirement is explicit.

The registry is generic over the workspace type and over the activity key, so the
application layer never imports wxPython, NVDA or the UI ``Activity`` enum. The
composition root supplies factories for native construction and an optional
disposer for native destruction.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Mapping
from logging import getLogger
from typing import Generic, TypeVar

log = getLogger(__name__)

WorkspaceT = TypeVar("WorkspaceT")


class ActivityRegistry(Generic[WorkspaceT]):
	"""Map activity keys to workspace slots and cache one workspace per slot."""

	def __init__(
		self,
		factories: Mapping[str, Callable[[], WorkspaceT]],
		*,
		dispose: Callable[[WorkspaceT], None] | None = None,
	) -> None:
		if not factories:
			raise ValueError("A workspace factory is required for at least one slot")
		for slot, factory in factories.items():
			if not isinstance(slot, str) or not slot.strip():
				raise ValueError("Workspace slot names must not be empty")
			if not callable(factory):
				raise TypeError(f"Factory for slot {slot!r} must be callable")
		self._factories = dict(factories)
		self._dispose = dispose
		self._instances: dict[str, WorkspaceT] = {}
		self._activity_slots: dict[Hashable, str] = {}

	def register(self, activity: Hashable, slot: str) -> None:
		"""Bind one activity key to an existing workspace slot."""
		if slot not in self._factories:
			raise ValueError(f"Unknown workspace slot {slot!r}")
		self._activity_slots[activity] = slot

	def slot_for(self, activity: Hashable) -> str | None:
		return self._activity_slots.get(activity)

	def resolve(self, activity: Hashable) -> WorkspaceT | None:
		"""Return the cached workspace for an activity, if it has been created."""
		slot = self.slot_for(activity)
		return None if slot is None else self._instances.get(slot)

	def get_or_create(self, activity: Hashable) -> WorkspaceT:
		"""Return the cached workspace for an activity, creating it on first use."""
		slot = self.slot_for(activity)
		if slot is None:
			raise LookupError(f"Activity {activity!r} has no workspace slot")
		workspace = self._instances.get(slot)
		if workspace is None:
			workspace = self._factories[slot]()
			self._instances[slot] = workspace
		return workspace

	def instance(self, slot: str) -> WorkspaceT | None:
		return self._instances.get(slot)

	def install(self, slot: str, workspace: WorkspaceT) -> None:
		"""Adopt an externally created workspace into an empty slot."""
		if slot not in self._factories:
			raise ValueError(f"Unknown workspace slot {slot!r}")
		existing = self._instances.get(slot)
		if existing is not None and existing is not workspace:
			raise ValueError(f"Workspace slot {slot!r} is already occupied")
		self._instances[slot] = workspace

	def drop(self, slot: str) -> WorkspaceT | None:
		"""Forget a workspace without disposing it (its owner already did)."""
		return self._instances.pop(slot, None)

	def retire(self, slot: str) -> bool:
		"""Dispose a cached workspace and forget it; repeated calls are safe."""
		workspace = self._instances.pop(slot, None)
		if workspace is None:
			return False
		if self._dispose is not None:
			try:
				self._dispose(workspace)
			except Exception:
				log.exception("Could not dispose workspace in slot %s", slot)
		return True

	def slot_of(self, workspace: WorkspaceT) -> str | None:
		"""Return the slot holding this exact workspace instance, if any."""
		for slot, candidate in self._instances.items():
			if candidate is workspace:
				return slot
		return None

	def instances(self) -> tuple[WorkspaceT, ...]:
		return tuple(self._instances.values())

	def slots(self) -> tuple[str, ...]:
		return tuple(self._instances)

	def close_all(self) -> None:
		"""Retire every cached workspace, attempting each disposal independently."""
		for slot in tuple(self._instances):
			self.retire(slot)
