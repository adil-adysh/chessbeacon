from __future__ import annotations

import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	AccountAuthStatus,
	AuthorizationRequirement,
	PendingOperationContext,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.account_service import LichessAccountService
from globalPlugins.accessibleLichess.accessible_lichess.lichess.auth import (
	RACER_SCOPES,
	REQUESTABLE_SCOPES,
	REQUIRED_SCOPES,
	LichessOAuth,
	OAuthError,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.gateway import LichessApiGateway
from globalPlugins.accessibleLichess.accessible_lichess.lichess.persistent_store import PersistentLichessStore
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse
from globalPlugins.accessibleLichess.accessible_lichess.policies.service import PolicyService


class MemoryCredentials:
	def __init__(self, initial: str | None = None) -> None:
		self.value = initial

	def load(self) -> str | None:
		return self.value

	def save(self, token: str) -> None:
		self.value = token

	def clear(self) -> None:
		self.value = None


class FakeAccountEvents:
	def __init__(self, *_args, **_kwargs) -> None:
		self.started = False
		self.closed = False

	def start(self) -> None:
		self.started = True

	def close(self) -> None:
		self.closed = True


def _valid_transport(url: str, timeout: float, headers: dict, method: str, body: bytes | None) -> HTTPResponse:
	if url.endswith("/api/token/test"):
		token = (body or b"").decode("utf-8")
		return HTTPResponse(
			200,
			{},
			(
				f'{{"{token}":{{"userId":"acc-1","scopes":"board:play,challenge:read,challenge:write,study:read"}}}}'
			).encode(),
		)
	if url.endswith("/api/account"):
		return HTTPResponse(
			200,
			{},
			b'{"id":"acc-1","username":"PlayerOne","perfs":{"bullet":{"rating":1300},'
			b'"blitz":{"rating":1500},"rapid":{"rating":1700},"classical":{"rating":1800}}}',
		)
	if url.endswith("/api/token") and method == "DELETE":
		return HTTPResponse(204, {}, b"")
	return HTTPResponse(404, {}, b"")


def test_account_service_restores_saved_credentials_and_preserves_token_on_offline_error() -> None:
	store = PersistentLichessStore(":memory:")
	store.save_account_profile(
		account_id="acc-1",
		username="PlayerOne",
		granted_scopes=("board:play", "study:read"),
		last_verified_at=10.0,
	)
	creds = MemoryCredentials("saved-tok")

	def offline_transport(*_args):
		raise OSError("network down")

	gateway = LichessApiGateway(transport=offline_transport)
	try:
		oauth = LichessOAuth("chessbeacon-nvda", creds, transport=offline_transport)
		svc = LichessAccountService(
			oauth=oauth,
			gateway=gateway,
			store=store,
			active_game_guard=MemoryCredentials(),
			account_events_factory=lambda c, on_e, on_s: FakeAccountEvents(),
		)
		assert svc.state().status is AccountAuthStatus.RESTORING
		assert svc.state().username == "PlayerOne"
		restored = svc.restore_saved_account()
		assert restored.status is AccountAuthStatus.TEMPORARILY_UNAVAILABLE
		assert restored.username == "PlayerOne"
		assert creds.load() == "saved-tok"
		svc.close()
	finally:
		gateway.close()
		store.close()


def test_account_service_marks_revoked_token_and_rejects_obsolete_restoration_after_sign_out() -> None:
	store = PersistentLichessStore(":memory:")
	creds = MemoryCredentials("old-tok")
	entered_restore = threading.Event()
	release_restore = threading.Event()

	def slow_valid_transport(url, timeout, headers, method, body):
		if url.endswith("/api/token/test"):
			entered_restore.set()
			assert release_restore.wait(timeout=2.0)
		return _valid_transport(url, timeout, headers, method, body)

	gateway = LichessApiGateway(transport=slow_valid_transport)
	try:
		oauth = LichessOAuth("chessbeacon-nvda", creds, transport=slow_valid_transport)
		svc = LichessAccountService(
			oauth=oauth,
			gateway=gateway,
			store=store,
			active_game_guard=MemoryCredentials(),
			account_events_factory=lambda c, on_e, on_s: FakeAccountEvents(),
		)
		svc.restore_saved_account_async()
		assert entered_restore.wait(timeout=2.0)
		# Sign out while restoration is in flight; late restoration must NOT re-verify!
		done = threading.Event()
		svc.sign_out(on_complete=lambda _ok, _err: done.set())
		assert done.wait(timeout=2.0)
		release_restore.set()
		threading.Event().wait(0.05)
		assert svc.state().status is AccountAuthStatus.SIGNED_OUT
		svc.close()
	finally:
		gateway.close()
		store.close()


def test_account_service_resumes_non_mutation_operation_after_sign_in_and_blocks_blind_mutation() -> None:
	store = PersistentLichessStore(":memory:")
	creds = MemoryCredentials(None)

	def oauth_transport(url, timeout, headers, method, body):
		if url.endswith("/api/token"):
			return HTTPResponse(200, {}, b'{"access_token":"fresh-tok","token_type":"bearer"}')
		return _valid_transport(url, timeout, headers, method, body)

	gateway = LichessApiGateway(transport=oauth_transport)
	try:
		oauth = LichessOAuth("chessbeacon-nvda", creds, transport=oauth_transport)
		svc = LichessAccountService(
			oauth=oauth,
			gateway=gateway,
			store=store,
			active_game_guard=MemoryCredentials(),
			account_events_factory=lambda c, on_e, on_s: FakeAccountEvents(),
		)
		resumed = threading.Event()
		unavail: list[str] = []

		def browser_open(auth_url: str) -> bool:
			query = parse_qs(urlsplit(auth_url).query)
			redirect_uri, state = query["redirect_uri"][0], query["state"][0]
			threading.Thread(
				target=lambda: urlopen(f"{redirect_uri.replace('localhost', '127.0.0.1')}?" + urlencode({"code": "c1", "state": state}), timeout=5).close(),
				daemon=True,
			).start()
			return True

		# Patch the validated authorization entry point so the loopback callback
		# is delivered without opening a real browser.
		orig_authorize = oauth.authorize_validated
		oauth.authorize_validated = lambda **kw: orig_authorize(browser_open=browser_open, callback_timeout=2, cancel_event=kw.get("cancel_event"))  # type: ignore[method-assign]

		svc.authorize_operation(
			AuthorizationRequirement(scopes=("study:read",), description="Search broadcasts"),
			resumed.set,
			pending=PendingOperationContext("search", "Search broadcasts", "officialBroadcasts", query="world"),
			on_unavailable=unavail.append,
		)
		assert resumed.wait(timeout=3.0)
		assert svc.state().status is AccountAuthStatus.VERIFIED
		assert svc.state().username == "PlayerOne"

		# Mutation while signed out must NOT auto-replay blindly even after sign-in completes
		done_out = threading.Event()
		svc.sign_out(on_complete=lambda *_: done_out.set())
		assert done_out.wait(timeout=2.0)
		mut_ran = [False]
		mut_unavail: list[str] = []
		svc.authorize_operation(
			AuthorizationRequirement(scopes=("challenge:write",), description="Accept challenge", is_mutation=True),
			lambda: mut_ran.__setitem__(0, True),
			on_unavailable=mut_unavail.append,
		)
		deadline = time.monotonic() + 3.0
		while time.monotonic() < deadline and svc.state().status is not AccountAuthStatus.VERIFIED:
			threading.Event().wait(0.01)
		assert svc.state().status is AccountAuthStatus.VERIFIED
		assert mut_ran[0] is False
		assert mut_unavail
		svc.close()
	finally:
		gateway.close()
		store.close()


def test_account_service_blocks_sign_out_when_game_is_actively_playing_and_saves_marker() -> None:
	store = PersistentLichessStore(":memory:")
	creds = MemoryCredentials("tok")
	guard = MemoryCredentials()
	policy = PolicyService()
	policy.register_active_competitive_game("livegame1")
	gateway = LichessApiGateway(transport=_valid_transport)
	try:
		svc = LichessAccountService(
			oauth=LichessOAuth("chessbeacon-nvda", creds, transport=_valid_transport),
			gateway=gateway,
			store=store,
			policy_service=policy,
			active_game_guard=guard,
			account_events_factory=lambda c, on_e, on_s: FakeAccountEvents(),
			can_sign_out_check=lambda: "Finish or resign first.",
		)
		assert svc.restore_saved_account().status is AccountAuthStatus.VERIFIED
		assert svc.state().perf_ratings == (
			("bullet", 1300), ("blitz", 1500), ("rapid", 1700), ("classical", 1800),
		)
		outcomes: list[tuple[bool, str | None]] = []
		assert svc.sign_out(on_complete=lambda ok, msg: outcomes.append((ok, msg))) is False
		assert outcomes == [(False, "Finish or resign first.")]
		assert svc.state().status is AccountAuthStatus.VERIFIED

		# Once game ends, sign out succeeds and persists protected marker.
		svc._can_sign_out_check = None
		done = threading.Event()
		assert svc.sign_out(on_complete=lambda ok, msg: (outcomes.append((ok, msg)), done.set())) is True
		assert done.wait(timeout=2.0)
		assert svc.state().status is AccountAuthStatus.SIGNED_OUT
		assert "livegame1" in (guard.load() or "")
		svc.close()
	finally:
		gateway.close()
		store.close()

def test_missing_social_scope_is_reported_without_restarting_authorization() -> None:
	store = PersistentLichessStore(":memory:")
	creds = MemoryCredentials("saved-token")
	gateway = LichessApiGateway(transport=_valid_transport)
	try:
		svc = LichessAccountService(
			oauth=LichessOAuth("chessbeacon-nvda", creds, transport=_valid_transport),
			gateway=gateway,
			store=store,
			active_game_guard=MemoryCredentials(),
			account_events_factory=lambda c, on_e, on_s: FakeAccountEvents(),
		)
		assert svc.restore_saved_account().status is AccountAuthStatus.VERIFIED
		ran: list[bool] = []
		messages: list[str] = []
		result = svc.authorize_operation(
			AuthorizationRequirement(scopes=("follow:read",), description="read followed players"),
			lambda: ran.append(True),
			on_unavailable=messages.append,
		)
		assert result is False
		assert ran == []
		assert len(messages) == 1
		assert "Additional Lichess permission" in messages[0]
		assert "follow:read" in messages[0]
		# The session is untouched: gameplay and challenges keep working.
		assert svc.state().status is AccountAuthStatus.VERIFIED
		assert svc.state().grants(("board:play", "challenge:write"))
		svc.close()
	finally:
		gateway.close()
		store.close()


def test_declined_reauthorization_preserves_existing_capabilities() -> None:
	store = PersistentLichessStore(":memory:")
	creds = MemoryCredentials("saved-token")
	gateway = LichessApiGateway(transport=_valid_transport)
	try:
		oauth = LichessOAuth("chessbeacon-nvda", creds, transport=_valid_transport)
		svc = LichessAccountService(
			oauth=oauth,
			gateway=gateway,
			store=store,
			active_game_guard=MemoryCredentials(),
			account_events_factory=lambda c, on_e, on_s: FakeAccountEvents(),
		)
		before = svc.restore_saved_account()
		assert before.status is AccountAuthStatus.VERIFIED

		requested_scopes = tuple(
			scope
			for scope in REQUESTABLE_SCOPES
			if scope in before.granted_scopes | set(REQUIRED_SCOPES) | set(RACER_SCOPES)
		)
		seen_scopes: list[tuple[str, ...]] = []
		def declined(**kwargs):
			seen_scopes.append(kwargs["scopes"])
			raise OAuthError("Lichess authorization was not completed")

		oauth.authorize_validated = declined  # type: ignore[method-assign]
		failures: list[str] = []
		assert svc.reauthorize(on_failure=failures.append, scopes=requested_scopes) is True
		deadline = time.monotonic() + 2.0
		while time.monotonic() < deadline and svc.state().status is AccountAuthStatus.AUTHORIZING:
			threading.Event().wait(0.01)
		assert failures
		assert seen_scopes == [requested_scopes]
		state = svc.state()
		assert state.status is AccountAuthStatus.VERIFIED
		assert state.account_id == "acc-1"
		assert state.granted_scopes == before.granted_scopes
		assert creds.load() == "saved-token"
		svc.close()
	finally:
		gateway.close()
		store.close()
