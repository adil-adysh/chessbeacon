"""Capability probing has one implementation for every UI adapter."""

from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.capability_probe import (
	CapabilityProbe,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import (
	Capability,
	PolicyError,
)


def test_allows_returns_true_when_the_requirement_passes() -> None:
	seen = []
	probe = CapabilityProbe(lambda capability: seen.append(capability))

	assert probe.allows(Capability.ENGINE_RECOMMENDATIONS) is True
	assert seen == [Capability.ENGINE_RECOMMENDATIONS]


def test_allows_is_false_when_the_requirement_raises_a_policy_error() -> None:
	def deny(_capability) -> None:
		raise PolicyError("not for this source")

	probe = CapabilityProbe(deny)

	assert probe.allows(Capability.HYPOTHETICAL_BRANCH_EDITING) is False


def test_denial_returns_the_source_specific_policy_error() -> None:
	error = PolicyError("active competitive game")

	def deny(_capability) -> None:
		raise error

	probe = CapabilityProbe(deny)

	assert probe.denial(Capability.ENGINE_RECOMMENDATIONS) is error


def test_denial_is_stable_when_the_capability_is_allowed() -> None:
	probe = CapabilityProbe(lambda _capability: None)

	denial = probe.denial(Capability.ENGINE_RECOMMENDATIONS)

	assert isinstance(denial, PolicyError)
	assert "engineRecommendations" in str(denial)


def test_the_probe_requires_a_callable_requirement() -> None:
	with pytest.raises(TypeError, match="callback"):
		CapabilityProbe(None)
