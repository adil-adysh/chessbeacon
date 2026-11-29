from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.models import (
	MoveSubmissionState,
	OnlineSessionState,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.online_session import OnlineGameSession
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import (
	Capability,
	GameContext,
	PolicyError,
)


class FakeAPI:
	def __init__(self, error=None):
		self.calls = []
		self.error = error

	def post(self, path):
		self.calls.append(path)
		if self.error:
			raise self.error
		return b''


def game_full(variant: str = "standard") -> dict:
	return {
		"type": "gameFull",
		"id": "game-1",
		"rated": True,
		"variant": {"key": variant},
		"clock": {"initial": 300, "increment": 2},
		"white": {"id": "me", "name": "Local"},
		"black": {"id": "opponent", "name": "Other"},
		"state": {"moves": "", "wtime": 300000, "btime": 300000, "status": "started"},
	}


def test_server_game_events_rebuild_authoritative_position_and_confirm_pending_move() -> None:
	api = FakeAPI()
	clock = [100.0]
	session = OnlineGameSession(api, "me", ChessController(), monotonic=lambda: clock[0])
	session.apply_event(game_full())
	assert session.snapshot.fen.endswith(" w KQkq - 0 1")
	pending = session.submit_move("e2e4")
	assert pending.state is MoveSubmissionState.PENDING_CONFIRMATION
	assert session.snapshot.moves == ()
	assert api.calls == ["/api/board/game/game-1/move/e2e4"]
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	assert session.snapshot.moves == ("e2e4",)
	assert session.pending_move.state is MoveSubmissionState.CONFIRMED
	clock[0] += 3
	assert session.clock.remaining_black == pytest.approx(297.0)
	assert session.state is OnlineSessionState.PLAYING


def test_timeout_keeps_move_pending_and_does_not_retry_blindly() -> None:
	api = FakeAPI(TimeoutError("response lost"))
	session = OnlineGameSession(api, "me", ChessController())
	session.apply_event(game_full())
	pending = session.submit_move("e2e4")
	assert pending.state is MoveSubmissionState.PENDING_CONFIRMATION
	assert len(api.calls) == 1


def test_nonstandard_variant_is_rejected_before_position_is_created() -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	with pytest.raises(ValueError, match="standard"):
		session.apply_event(game_full("atomic"))
	assert session.snapshot is None


def test_standard_game_without_a_realtime_clock_can_be_resumed() -> None:
	event = game_full()
	event["clock"] = None
	state = event["state"]
	state.pop("wtime")
	state.pop("btime")
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	assert session.apply_event(event) is True
	assert session.snapshot.status == "started"
	assert session.clock.remaining_white is None


def test_replayed_stale_game_full_does_not_roll_back_authoritative_moves() -> None:
	session = OnlineGameSession(FakeAPI(), "me", ChessController())
	full = game_full()
	session.apply_event(full)
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	assert session.apply_event(full) is False
	assert session.snapshot.moves == ("e2e4",)


def test_game_session_locks_engine_capabilities_until_server_completion() -> None:
	controller = ChessController()
	session = OnlineGameSession(FakeAPI(), "me", chess_controller=controller)
	session.apply_event(game_full())
	assert controller.context is GameContext.ACTIVE_COMPETITIVE_GAME
	assert controller.fen == session.snapshot.fen
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False
	with pytest.raises(PolicyError):
		controller.set_context(GameContext.OFFLINE_ANALYSIS)
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "resign", "winner": "black"})
	assert controller.fen == session.snapshot.fen
	assert controller.context is GameContext.COMPLETED_GAME_REVIEW
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is True
	assert session.apply_event(game_full()) is False
	assert session.state is OnlineSessionState.COMPLETED
	assert controller.context is GameContext.COMPLETED_GAME_REVIEW


def test_game_actions_use_supported_draw_and_confirmed_destructive_endpoints() -> None:
	api = FakeAPI()
	session = OnlineGameSession(api, "me", ChessController())
	session.apply_event(game_full())
	session.offer_draw()
	session.apply_event({"type": "gameState", "moves": "", "wtime": 300000, "btime": 300000, "status": "started", "bdraw": True})
	session.accept_draw()
	session.decline_draw()
	with pytest.raises(ValueError, match="confirm"):
		session.resign(confirm=False)
	session.resign(confirm=True)
	assert api.calls == [
		"/api/board/game/game-1/draw/yes",
		"/api/board/game/game-1/draw/yes",
		"/api/board/game/game-1/draw/no",
		"/api/board/game/game-1/resign",
	]
