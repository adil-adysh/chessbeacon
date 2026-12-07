from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.operations import (
	OperationCoordinator,
	OperationKind,
	OperationState,
)


def test_operation_ticket_completes_only_once() -> None:
	coordinator = OperationCoordinator("workspace-1")
	ticket = coordinator.begin(OperationKind.GAME_IMPORT, identity="abcd1234")
	assert coordinator.status(ticket).state is OperationState.PENDING
	assert coordinator.is_active(OperationKind.GAME_IMPORT) is True
	assert coordinator.start(ticket) is True
	assert coordinator.status(ticket).state is OperationState.RUNNING
	assert coordinator.complete(ticket) is True
	assert coordinator.status(ticket).state is OperationState.COMPLETED
	assert coordinator.is_valid(ticket) is False
	assert coordinator.is_active(OperationKind.GAME_IMPORT) is False


def test_source_generation_change_supersedes_in_flight_operations() -> None:
	coordinator = OperationCoordinator("workspace-1")
	ticket = coordinator.begin(OperationKind.GAME_IMPORT, identity="abcd1234")
	coordinator.start(ticket)
	coordinator.advance_generation()

	assert coordinator.is_valid(ticket) is False
	assert coordinator.status(ticket).state is OperationState.SUPERSEDED
	assert coordinator.complete(ticket) is False


def test_generation_change_retires_operations_before_any_other_call() -> None:
	coordinator = OperationCoordinator("workspace-1")
	imported = coordinator.begin(OperationKind.GAME_IMPORT, identity="abcd1234")
	saved = coordinator.begin(OperationKind.PGN_SAVE, identity="game.pgn")
	coordinator.start(imported)
	coordinator.start(saved)

	coordinator.advance_generation()

	assert coordinator.status(imported).state is OperationState.SUPERSEDED
	assert coordinator.status(saved).state is OperationState.SUPERSEDED


def test_newer_request_supersedes_the_previous_one_of_the_same_kind() -> None:
	coordinator = OperationCoordinator("workspace-1")
	first = coordinator.begin(OperationKind.GAME_IMPORT, identity="aaaaaaaa")
	second = coordinator.begin(OperationKind.GAME_IMPORT, identity="bbbbbbbb")

	assert coordinator.status(first).state is OperationState.SUPERSEDED
	assert coordinator.is_valid(first) is False
	assert coordinator.is_valid(second) is True


def test_operation_kinds_are_independent() -> None:
	coordinator = OperationCoordinator("workspace-1")
	imported = coordinator.begin(OperationKind.GAME_IMPORT, identity="abcd1234")
	saved = coordinator.begin(OperationKind.PGN_SAVE, identity="game.pgn")

	assert imported.request_id == 1
	assert saved.request_id == 1
	assert coordinator.is_valid(imported) is True
	assert coordinator.is_valid(saved) is True
	assert coordinator.complete(imported) is True
	assert coordinator.is_valid(saved) is True


def test_failed_operation_releases_the_kind_for_a_retry() -> None:
	coordinator = OperationCoordinator("workspace-1")
	ticket = coordinator.begin(OperationKind.PGN_SAVE, identity="game.pgn")
	coordinator.fail(ticket)
	assert coordinator.status(ticket).state is OperationState.FAILED
	retry = coordinator.begin(OperationKind.PGN_SAVE, identity="game.pgn")
	assert coordinator.is_valid(retry) is True


def test_close_cancels_active_operations_and_rejects_new_ones() -> None:
	coordinator = OperationCoordinator("workspace-1")
	ticket = coordinator.begin(OperationKind.GAME_IMPORT, identity="abcd1234")
	coordinator.close()
	assert coordinator.status(ticket).state is OperationState.CANCELLED
	assert coordinator.is_valid(ticket) is False
	with pytest.raises(RuntimeError):
		coordinator.begin(OperationKind.GAME_IMPORT, identity="abcd1234")


def test_tickets_from_another_workspace_are_never_valid() -> None:
	first = OperationCoordinator("workspace-1")
	second = OperationCoordinator("workspace-2")
	ticket = first.begin(OperationKind.GAME_IMPORT, identity="abcd1234")
	assert second.is_valid(ticket) is False
	assert first.is_valid(ticket) is True


def test_invalid_identity_and_workspace_are_rejected() -> None:
	with pytest.raises(ValueError):
		OperationCoordinator("")
	coordinator = OperationCoordinator("workspace-1")
	with pytest.raises(ValueError):
		coordinator.begin(OperationKind.GAME_IMPORT, identity=" ")
