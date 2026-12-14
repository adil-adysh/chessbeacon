import pytest
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import (
	Capability,
	GameContext,
	PolicyAction,
	PolicyError,
	PolicyReasonCode,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.service import (
	UNKNOWN_ACCOUNT_ACTIVITY_MARKER,
	AccountActivitySnapshot,
	PolicyRequest,
	PolicyService,
	decode_protected_account_marker,
	encode_protected_account_marker,
)


def request(
	action: PolicyAction = PolicyAction.ENGINE_ANALYSIS,
	*,
	context: GameContext = GameContext.OFFLINE_ANALYSIS,
	capabilities=frozenset({Capability.ENGINE_RECOMMENDATIONS}),
	position_writable: bool = True,
	authorization_fresh: bool = True,
) -> PolicyRequest:
	return PolicyRequest(
		action=action,
		context=context,
		source_capabilities=capabilities,
		position_writable=position_writable,
		authorization_fresh=authorization_fresh,
	)


def test_policy_service_allows_offline_engine_without_connected_account() -> None:
	service = PolicyService()

	decision = service.evaluate(request())

	assert decision.allowed
	assert decision.reason_code is None
	assert decision.policy_revision == service.revision


def test_policy_denial_emits_only_the_action_and_stable_reason_code() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.application.diagnostics import DiagnosticKind

	class RecordingSink:
		def __init__(self):
			self.events = []

		def record(self, event):
			self.events.append(event)

	sink = RecordingSink()
	service = PolicyService(diagnostic_sink=sink)
	service.register_active_competitive_game("private-game-id")
	decision = service.evaluate(request(context=GameContext.ACTIVE_COMPETITIVE_GAME))

	assert not decision.allowed
	event = sink.events[-1]
	assert event.kind is DiagnosticKind.POLICY_DENIED
	assert event.operation == PolicyAction.ENGINE_ANALYSIS.value
	assert event.reason_code == PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME.value
	assert "private-game-id" not in repr(event)


def test_failing_diagnostic_sink_does_not_change_policy_decision() -> None:
	class FailingSink:
		def record(self, _event):
			raise RuntimeError("private details must not escape")

	service = PolicyService(diagnostic_sink=FailingSink())
	service.register_active_competitive_game("private-game-id")

	decision = service.evaluate(request(context=GameContext.ACTIVE_COMPETITIVE_GAME))

	assert not decision.allowed
	assert decision.reason_code is PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME


def test_unknown_relevant_account_activity_blocks_sensitive_engine_context_until_reconcile() -> None:
	service = PolicyService()
	service.mark_account_activity_unknown()
	competitive_request = request(context=GameContext.ACTIVE_COMPETITIVE_GAME)

	blocked = service.evaluate(competitive_request)
	assert not blocked.allowed
	assert blocked.reason_code is PolicyReasonCode.ACCOUNT_ACTIVITY_UNKNOWN

	service.reconcile_active_competitive_games(())
	context_denied = service.evaluate(competitive_request)
	assert not context_denied.allowed
	assert context_denied.reason_code is PolicyReasonCode.CONTEXT_RESTRICTED


def test_hypothetical_branch_editing_does_not_require_engine_access() -> None:
	service = PolicyService()

	decision = service.evaluate(
		request(
			PolicyAction.HYPOTHETICAL_BRANCH_EDITING,
			capabilities=frozenset({Capability.HYPOTHETICAL_BRANCH_EDITING}),
		)
	)

	assert decision.allowed


@pytest.mark.parametrize(
	("context", "reason"),
	[
		(GameContext.ACTIVE_COMPETITIVE_GAME, PolicyReasonCode.CONTEXT_RESTRICTED),
		(GameContext.CORRESPONDENCE_GAME, PolicyReasonCode.CORRESPONDENCE_RESTRICTED),
	],
)
def test_hypothetical_branch_editing_is_denied_for_competitive_sources(
	context: GameContext, reason: PolicyReasonCode
) -> None:
	service = PolicyService()
	decision = service.evaluate(
		request(
			PolicyAction.HYPOTHETICAL_BRANCH_EDITING,
			context=context,
			capabilities=frozenset({Capability.HYPOTHETICAL_BRANCH_EDITING}),
		)
	)

	assert not decision.allowed
	assert decision.reason_code is reason


def test_public_spectator_branch_editing_is_independent_of_account_activity() -> None:
	service = PolicyService()
	request_value = request(
		PolicyAction.HYPOTHETICAL_BRANCH_EDITING,
		context=GameContext.LIVE_SPECTATOR,
		capabilities=frozenset({Capability.HYPOTHETICAL_BRANCH_EDITING}),
	)

	assert service.evaluate(request_value).allowed
	service.mark_account_activity_unknown()
	unknown = service.evaluate(request_value)
	assert unknown.allowed

	service.reconcile_active_competitive_games(())
	assert service.evaluate(request_value).allowed
	service.register_active_competitive_game("playing-game")
	active = service.evaluate(request_value)
	assert active.allowed


def test_engine_recommendations_still_require_the_engine_capability() -> None:
	service = PolicyService()
	decision = service.evaluate(
		request(
			PolicyAction.ENGINE_ANALYSIS,
			capabilities=frozenset({Capability.HYPOTHETICAL_BRANCH_EDITING}),
		)
	)

	assert not decision.allowed
	assert decision.reason_code is PolicyReasonCode.SOURCE_CAPABILITY_UNAVAILABLE


def test_protected_account_marker_distinguishes_never_connected_from_unknown() -> None:
	never_connected = AccountActivitySnapshot(frozenset(), False, True, 0)
	unknown = AccountActivitySnapshot(frozenset(), True, False, 4)

	assert encode_protected_account_marker(never_connected) is None
	assert decode_protected_account_marker(None) == never_connected
	assert encode_protected_account_marker(unknown) == UNKNOWN_ACCOUNT_ACTIVITY_MARKER
	assert decode_protected_account_marker(UNKNOWN_ACCOUNT_ACTIVITY_MARKER) == AccountActivitySnapshot(
		frozenset(), True, False, 0
	)


def test_protected_account_marker_restores_active_ids_as_unconfirmed() -> None:
	marker = encode_protected_account_marker(
		AccountActivitySnapshot(frozenset({"game-b", "game-a"}), True, True, 8)
	)

	assert marker == "game-a,game-b"
	assert decode_protected_account_marker(marker) == AccountActivitySnapshot(
		frozenset({"game-a", "game-b"}), True, False, 0
	)


def test_protected_account_marker_rejects_empty_id_segments() -> None:
	with pytest.raises(ValueError, match="empty game id"):
		decode_protected_account_marker("game-a,,game-b")


def test_engine_account_checks_apply_to_every_analysis_source() -> None:
	service = PolicyService()
	service.reconcile_active_competitive_games({"correspondence-1"})

	for context in (
		GameContext.OFFLINE_ANALYSIS,
		GameContext.COMPLETED_GAME_REVIEW,
		GameContext.LIVE_SPECTATOR,
		GameContext.TRAINING,
	):
		decision = service.evaluate(request(context=context))
		assert not decision.allowed
		assert decision.reason_code is PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME

	competitive = service.evaluate(request(context=GameContext.ACTIVE_COMPETITIVE_GAME))
	assert not competitive.allowed
	assert competitive.reason_code is PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME

	correspondence = service.evaluate(request(context=GameContext.CORRESPONDENCE_GAME))
	assert not correspondence.allowed
	assert correspondence.reason_code is PolicyReasonCode.CORRESPONDENCE_RESTRICTED


def test_correspondence_context_has_a_stable_restriction_reason() -> None:
	service = PolicyService()
	decision = service.evaluate(request(context=GameContext.CORRESPONDENCE_GAME))

	assert not decision.allowed
	assert decision.reason_code is PolicyReasonCode.CORRESPONDENCE_RESTRICTED


def test_missing_source_capability_is_rejected() -> None:
	service = PolicyService()
	decision = service.evaluate(request(capabilities=frozenset()))

	assert not decision.allowed
	assert decision.reason_code is PolicyReasonCode.SOURCE_CAPABILITY_UNAVAILABLE


def test_real_move_is_rejected_when_source_does_not_grant_move_submission() -> None:
	service = PolicyService()
	decision = service.evaluate(
		request(
			PolicyAction.REAL_MOVE_SUBMISSION,
			capabilities=frozenset({Capability.ENGINE_RECOMMENDATIONS}),
		)
	)

	assert not decision.allowed
	assert decision.reason_code is PolicyReasonCode.SOURCE_CAPABILITY_UNAVAILABLE


@pytest.mark.parametrize(
	("position_writable", "authorization_fresh", "reason"),
	[
		(False, True, PolicyReasonCode.POSITION_NOT_WRITABLE),
		(True, False, PolicyReasonCode.AUTHORIZATION_STALE),
	],
)
def test_real_move_requires_a_writable_fresh_source(
	position_writable: bool,
	authorization_fresh: bool,
	reason: PolicyReasonCode,
) -> None:
	service = PolicyService()
	decision = service.evaluate(
		request(
			PolicyAction.REAL_MOVE_SUBMISSION,
			capabilities=frozenset({Capability.MOVE_SUBMISSION}),
			position_writable=position_writable,
			authorization_fresh=authorization_fresh,
		)
	)

	assert not decision.allowed
	assert decision.reason_code is reason


def test_decision_revision_becomes_stale_after_policy_change() -> None:
	service = PolicyService()
	decision = service.evaluate(request())
	assert service.is_current(decision)

	service.register_active_competitive_game("game-1")

	assert not service.is_current(decision)


def test_require_preserves_reason_code_on_policy_error() -> None:
	service = PolicyService()
	service.register_active_competitive_game("game-1")

	with pytest.raises(PermissionError) as error:
		service.require(request(context=GameContext.ACTIVE_COMPETITIVE_GAME))

	assert error.value.reason_code is PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME


def test_shared_account_state_blocks_engine_use_in_independent_workspaces() -> None:
	service = PolicyService()
	offline = ChessController(policy_service=service)
	pgn = ChessController(policy_service=service)
	service.mark_account_activity_unknown()
	with pytest.raises(PolicyError):
		offline.require_capability(Capability.ENGINE_RECOMMENDATIONS)
	service.register_active_competitive_game("saved-correspondence-game")
	pgn.load_pgn('[Event "Review"]\n\n1. e4 *')
	for controller in (offline, pgn):
		with pytest.raises(PolicyError) as error:
			controller.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		assert error.value.reason_code is PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME


def test_branch_and_preview_engine_actions_share_engine_analysis_rule() -> None:
	service = PolicyService()
	service.register_active_competitive_game("game-1")
	for action in (
		PolicyAction.ENGINE_ANALYSIS,
		PolicyAction.ANALYSIS_MUTATION,
		PolicyAction.ENGINE_RESULT_PRESENTATION,
	):
		decision = service.evaluate(request(action, context=GameContext.ACTIVE_COMPETITIVE_GAME))
		assert not decision.allowed
		assert decision.reason_code is PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME


def test_revision_listener_receives_the_revision_of_its_own_transition() -> None:
	service = PolicyService()
	observed: list[int] = []

	def listener(revision: int) -> None:
		observed.append(revision)
		if revision == 1:
			# A newer transition while the first notification is still being delivered.
			service.mark_account_activity_unknown()

	service.subscribe_revision_changes(listener)
	service.register_active_competitive_game("game-1")

	assert observed == [1, 2]
	assert service.revision == 2


def test_superseded_revision_notifications_are_never_replayed() -> None:
	service = PolicyService()
	received: list[int] = []
	service.subscribe_revision_changes(received.append)

	service.register_active_competitive_game("game-1")
	service.register_active_competitive_game("game-2")
	service.remove_active_competitive_game("game-2")

	assert received == [1, 2, 3]
	assert received == sorted(set(received))


def test_capability_matrix_covers_every_capability_and_keeps_competitive_denials() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.policies import capabilities

	assert set(capabilities._ALLOWED_CONTEXTS) == set(Capability)
	for context in GameContext:
		for capability in Capability:
			expected = capabilities._ALLOWED_CONTEXTS[capability]
			assert capabilities.capability_allowed(context, capability) is (context in expected)
	for context in (GameContext.ACTIVE_COMPETITIVE_GAME, GameContext.CORRESPONDENCE_GAME):
		for capability in (
			Capability.ENGINE_RECOMMENDATIONS,
			Capability.AI_MOVE_SUGGESTIONS,
			Capability.EXTERNAL_EVALUATIONS,
			Capability.HYPOTHETICAL_BRANCH_EDITING,
		):
			assert not capabilities.capability_allowed(context, capability)
			assert capabilities.capability_allowed(context, Capability.BOARD_INSPECTION)

def test_a_capability_query_does_not_record_a_denial_but_enforcement_does() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.application.diagnostics import DiagnosticKind

	class RecordingSink:
		def __init__(self):
			self.events = []

		def record(self, event):
			self.events.append(event)

	sink = RecordingSink()
	service = PolicyService(diagnostic_sink=sink)
	service.register_active_competitive_game("private-game-id")
	query = PolicyRequest(
		action=PolicyAction.CAPABILITY_ACCESS,
		context=GameContext.ACTIVE_COMPETITIVE_GAME,
		source_capabilities=frozenset({Capability.ENGINE_RECOMMENDATIONS}),
		capability=Capability.ENGINE_RECOMMENDATIONS,
	)

	# The UI asks this on every render to enable or disable a control.
	assert service.evaluate(query, record_denial=False).allowed is False
	assert sink.events == []

	# A real refusal is recorded once, under the capability that was refused.
	controller = ChessController(GameContext.ACTIVE_COMPETITIVE_GAME, policy_service=service)
	with pytest.raises(PolicyError):
		controller.require_capability(Capability.ENGINE_RECOMMENDATIONS)

	assert [event.kind for event in sink.events] == [DiagnosticKind.POLICY_DENIED]
	assert sink.events[0].operation == Capability.ENGINE_RECOMMENDATIONS.value
	assert sink.events[0].reason_code == PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME.value
	assert "private-game-id" not in repr(sink.events[0])


def test_a_capability_query_through_the_controller_records_no_diagnostics() -> None:
	class RecordingSink:
		def __init__(self):
			self.events = []

		def record(self, event):
			self.events.append(event)

	sink = RecordingSink()
	controller = ChessController(
		GameContext.ACTIVE_COMPETITIVE_GAME,
		policy_service=PolicyService(diagnostic_sink=sink),
	)
	controller.policy_service.register_active_competitive_game("private-game-id")

	for _ in range(25):
		assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False

	assert sink.events == []
