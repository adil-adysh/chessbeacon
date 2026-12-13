"""One implementation of capability probing for UI adapters.

Dialogs need to answer "would this capability be allowed?" and "what denial
should be spoken?". Both used to wrap their own ``try/except PolicyError`` six
times. This probe delegates to the source-specific requirement callback and
keeps the policy decision in :mod:`policies`.
"""

from __future__ import annotations

from collections.abc import Callable

from ..policies.capabilities import Capability, PolicyError


class CapabilityProbe:
	"""Ask one capability requirement callback without duplicating policy logic."""

	def __init__(self, require: Callable[[Capability], None]) -> None:
		if not callable(require):
			raise TypeError("A capability requirement callback is required")
		self._require = require

	def allows(self, capability: Capability) -> bool:
		try:
			self._require(Capability(capability))
		except PolicyError:
			return False
		return True

	def denial(self, capability: Capability) -> PolicyError:
		capability = Capability(capability)
		try:
			self._require(capability)
		except PolicyError as error:
			return error
		return PolicyError(f"{capability.value} is not available for this source.")
