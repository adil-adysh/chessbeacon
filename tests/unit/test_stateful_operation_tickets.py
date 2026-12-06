from __future__ import annotations

import random

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.operations import (
	OperationCoordinator,
	OperationKind,
	OperationState,
)

_KINDS = (OperationKind.GAME_IMPORT, OperationKind.PGN_SAVE, OperationKind.BROADCAST_RESYNC)


@pytest.mark.parametrize("seed", range(10))
def test_seeded_operation_sequences_never_accept_stale_results(seed: int) -> None:
	rng = random.Random(seed)
	coordinator = OperationCoordinator("workspace-1")
	tickets = []
	invalidated: set = set()
	generation = coordinator.source_generation

	for index in range(80):
		action = rng.choice(("begin", "advance", "complete", "check"))
		if action == "begin":
			kind = rng.choice(_KINDS)
			tickets.append(coordinator.begin(kind, identity=f"request-{index}"))
		elif action == "advance":
			generation = coordinator.advance_generation()
			for ticket in tickets:
				if ticket.source_generation < generation:
					invalidated.add(ticket)
		elif action == "complete" and tickets:
			ticket = rng.choice(tickets)
			was_valid = coordinator.is_valid(ticket)
			completed = coordinator.complete(ticket)
			assert completed is was_valid
			if completed:
				assert ticket.source_generation == generation
				assert coordinator.status(ticket).state is OperationState.COMPLETED
			else:
				invalidated.add(ticket)
		elif action == "check" and tickets:
			ticket = rng.choice(tickets)
			valid = coordinator.is_valid(ticket)
			if ticket in invalidated:
				assert valid is False
			assert generation >= ticket.source_generation
			if not valid:
				invalidated.add(ticket)

	for ticket in tickets:
		if ticket in invalidated:
			assert coordinator.is_valid(ticket) is False
