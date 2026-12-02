# ChessBeacon Lichess Reliability and Account UX Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix stale Arena game selection and quadratic online-state replay, reduce redundant Lichess requests with bounded caches and refresh coalescing, and give account status/connect/sign-out consistent accessible controls.

**Architecture:** Keep `ChessDialog` as the owner of OAuth credentials, account streams, account-wide policy freshness, and online sessions. Add a small shared, bounded in-memory query cache injected into Lichess discovery clients; never use cached ongoing-game data to update policy. Tag tournament requests/events so selection changes invalidate old results. Reuse one account-control view adapter in Online, Watch Live, and Official Broadcasts while routing actions through the existing workspace owner.

**Tech Stack:** Python 3.11+, wx/NVDA UI adapters, bundled python-chess, pytest, Ruff, SCons.

**Spec:** User request in the task conversation; `AGENTS.md`; `docs/architecture.md`; `docs/keyboard_commands.md`; `docs/ui_navigation.md`; `docs/nvda_accessibility_test_checklist.md`.

## Global Constraints

- Preserve offline-first behavior and the add-on/package identifiers.
- Keep network I/O off NVDA's UI thread; workers publish immutable, request-tagged results.
- `OnlineGameSession` remains the authoritative owner of online chess state; Lichess remains authoritative for moves, clocks, and results.
- Cached account/game data is presentation-only. Policy authorization requires fresh authoritative account state; failures keep account activity unknown.
- Keep NVDA/wx imports in UI adapters. Do not modify vendored python-chess.
- Preserve keyboard scope, accessible labels, focus, concise speech, and existing challenge/game behavior.
- Work remains on `codex/lichess-reliability-ui`; no commits, pushes, merges, or publishing are part of this authorization.

## Review Focus

- A tournament switch during an active games stream must not show or enable games from the previous tournament; test cancellation, stale events, empty refreshes, and late event delivery.
- Incremental `gameState` application must preserve exact move history/FEN and leave state unchanged on invalid, shorter, or non-prefix histories.
- Cache expiry, force refresh, account/query key isolation, invalidation, and capacity eviction must be deterministic under a fake clock.
- No cache hit or stale fallback may reconcile the account's active competitive-game set or grant engine capabilities.
- Connecting or signing out from a spectator dialog must update its labels/actions while honoring the existing active-game guard.

---

### Task 1: Add a bounded Lichess query cache and adopt it for discovery

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/cache.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/tournament_watch.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/broadcasts.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/workspace_dialog.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/spectator_dialogs.py`
- Test: `tests/unit/test_lichess_cache.py`, `tests/unit/test_tournament_watch.py`, `tests/unit/test_lichess_broadcasts.py`

**Interfaces:**
- Add `LichessDataCache(capacity: int = 64, clock=monotonic)` with `get(key)`, `put(key, value, ttl_seconds)`, `invalidate(key)`, and `invalidate_prefix(prefix)`; entries include `fetched_at` and freshness.
- Cache keys are immutable tuples of strings. The cache is in-memory, bounded, thread-safe, and stores no credentials.
- Inject one cache owned by the retained `ChessDialog` into transient public Lichess dialogs/clients.
- Active Arena list TTL: 15 seconds; official broadcast index: 300 seconds; authenticated search: 60 seconds keyed by account ID, normalized query, and page. Manual refresh bypasses cache.
- Add a 15-second challenge-list cache tied to the `LichessChallenges` account-session instance; invalidate on challenge stream events and successful challenge mutations. `LichessGames.list_ongoing` remains uncached and authoritative.

- [x] Write fake-clock tests for miss, hit, expiry, explicit refresh bypass, key/account isolation, invalidation, and bounded eviction; verify failures leave no partial entry.
- [x] Run the focused cache/discovery tests and confirm the new cache test fails before implementation.
- [x] Implement the bounded cache and inject it only into display/query clients.
- [x] Verify a cached challenge list does not affect `AccountRefreshFence`, `PolicyService`, or account game reconciliation; ongoing games are fetched fresh on every authoritative refresh.
- [x] Run `python -m pytest tests/unit/test_lichess_cache.py tests/unit/test_tournament_watch.py tests/unit/test_lichess_broadcasts.py tests/unit/test_lichess_challenges.py -q`.

### Task 2: Make tournament selection and stream results request-scoped

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/tournament_watch.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/spectator_dialogs.py`
- Test: `tests/unit/test_tournament_watch.py`, `tests/unit/test_spectator_view_state.py`

**Interfaces:**
- Extend `TournamentWatchEvent` with `request_id` and `tournament_id` fields for game-stream events.
- `TournamentDiscoveryService.refresh_games(tournament_id)` supersedes the previous games request, signals cancellation, closes its stream through background cleanup, and starts a new generation without joining the UI thread.
- `cancel_games()` invalidates the current generation; `close()` cancels and closes all owned streams and joins workers only from existing background shutdown paths.
- `WatchLiveDialog` tracks selected tournament ID/request generation, clears games and disables Watch immediately on tournament change or when refresh removes selection, and applies only matching events.

- [x] Add service tests for replacing a blocked stream, cancellation, request identity on emitted events, and suppression of late events after replacement.
- [x] Add pure-state/UI-boundary tests for selection change, tournament removal, empty refresh, and stale events; ensure no old game remains actionable.
- [x] Verify the tests fail against current behavior.
- [x] Implement request generations, replacement cancellation, and dependent-list clearing without blocking the UI thread.
- [x] Run `python -m pytest tests/unit/test_tournament_watch.py tests/unit/test_spectator_view_state.py -q`.

### Task 3: Apply only newly appended online moves

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/online_session.py`
- Test: `tests/unit/test_lichess_online_session.py`

**Interfaces:**
- `_apply_state` keeps the existing move-prefix and stale-history rules, copies the current authoritative board, and applies only moves after `len(self._snapshot.moves)`.
- Assign the new board/snapshot/clock only after all appended UCI moves validate. Initial and reconnect `gameFull` events still build from the supplied starting FEN and replay authoritative history.

- [x] Add a test that counts `push_uci` calls and proves a one-ply update after a long prefix applies only one move.
- [x] Add tests for FEN/move-stack equality against full replay, invalid appended move atomicity, shorter history rejection, and reconnect full-state reconciliation.
- [x] Run tests to observe the incremental-work test fail against current implementation.
- [x] Implement the copied-board suffix application; remove the duplicate replay in the `gameFull` reconnect handoff.
- [x] Run focused session/stream tests (38 passed before reviewer hardening; session regressions pass after the hardening).
- [x] Preserve an existing authoritative game when a malformed reconnect `gameFull` is rejected; validate the new board and snapshot before replacing session state.

### Task 4: Share clear account controls across online and spectator screens

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/account_controls.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/workspace_dialog.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/spectator_dialogs.py`
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py`
- Test: `tests/unit/test_ui_navigation.py`, `tests/unit/test_ui_presentation_boundaries.py`

**Interfaces:**
- Add a shared `LichessAccountControls` wx adapter that presents a stable status label plus explicit `Connect account` and `Disconnect and log out` buttons; it never owns credentials or authorization.
- Expose public workspace host methods/properties for account status, connect, disconnect, and shared cache instead of having spectator dialogs read `_online_account` or call private handlers.
- Pass the retained workspace to Watch Live. Both spectator dialogs use the same adapter, refresh their display from the host state, and continue to route disconnect through the active-game persistence guard.
- Keep Online's `Refresh games` control separate and retain existing focus defaults.

- [x] Add pure helper tests for signed-out, connected, busy, and connection-error states; add source-boundary assertions for spectator account access through the host contract.
- [x] Verify the current “Connected as username” button/action mismatch is represented by a failing test.
- [x] Implement the shared adapter and make the account status/action labels consistent on Online, Watch Live, and Official Broadcasts.
- [x] Keep a blocked active-game logout visibly connected. On remote revocation failure, report that the device is signed out locally and clear account rows because `LichessOAuth.logout` clears local credentials in its `finally` path.
- [x] Keep logout retryable when the normal worker pool is full; run the bounded logout request on a dedicated background worker, and report a retryable signed-out state if that thread cannot start.
- [x] Run `python -m pytest tests/unit/test_ui_navigation.py tests/unit/test_ui_presentation_boundaries.py -q` (56 passed before the final added state-message case).

### Task 5: Coalesce account-list refreshes and present cache freshness

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/workspace_dialog.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/online_session.py`
- Test: `tests/unit/test_lichess_online_session.py`, `tests/unit/test_lichess_streams.py`, `tests/unit/test_ui_navigation.py`

**Interfaces:**
- Coalesce repeated event-driven account-list refresh requests into at most one in-flight refresh plus one follow-up refresh; preserve `AccountRefreshFence` request/activity revisions.
- Every successful authoritative refresh still calls `reconcile_active_competitive_games`; a challenge-cache hit may render challenge rows but must not satisfy the authoritative ongoing-game refresh.
- Surface “refreshing”, “last updated”, and stale/error status through accessible status text without clearing usable rows on a transient failure.

- [x] Add deterministic tests for a burst of challenge/game events producing one in-flight and one follow-up refresh, stale completion rejection, and fresh authoritative game reconciliation.
- [x] Verify burst tests fail before implementation.
- [x] Implement coalescing and explicit freshness presentation; ensure completing a burst releases the coordinator slot before the queued follow-up starts.
- [x] Run focused account stream, session, and UI navigation tests (112 passed after reviewer fixes).
- [x] Roll back a tournament request generation if its worker thread cannot start.

### Task 6: Align user-facing guidance and run full validation

**Files:**
- Modify: `README.md`
- Modify: `docs/architecture.md`
- Modify: `docs/keyboard_commands.md`
- Modify: `docs/ui_navigation.md`
- Modify: `docs/nvda_accessibility_test_checklist.md`
- Modify: `docs/ux_interaction_audit.md` (mark historical observations and correct stale current-source claims)

- [x] Document account controls in all three screens, cache freshness/refresh behavior, request-scoped tournament loading, and why cached data never authorizes fair-play decisions.
- [x] Add manual NVDA acceptance rows for account status/connect/logout in Watch Live and Official Broadcasts, status update after account changes, switching tournaments during a stream, focus restoration, and stale update rejection.
- [x] Run `python -m pytest` on the current checkout (806 passed).
- [x] Run `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` on the current checkout (all checks passed).
- [x] Run `python scripts/check_architecture.py` with its supported arguments and resolve boundary violations (passed).
- [x] Run `scons` and `python scripts/validate_addon_package.py` on the current checkout (build and package validation passed).
- [x] Record the remaining native NVDA/account/live-game acceptance work without claiming runtime success from headless tests.

## Delivery Notes

Keep all edits on `codex/lichess-reliability-ui`. Do not commit or push without explicit authorization. Preserve the user's existing untracked `docs/superpowers/plans/2026-12-01-workspace-architecture-refactor.md` in the source checkout; this implementation plan is separate and does not replace it.
