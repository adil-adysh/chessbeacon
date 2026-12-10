# ChessBeacon Lichess Platform Refactoring Report

Baseline inspected before refactoring: `main` (`32c56c0b0fd88c19fd5eb2b1f5a7a33471a5b6a7` plus focus commits `e2c4842`, `18d2e2b`, `b84f7ae`).
Target branch: `feat/lichess-platform`.

---

## A. Validated Architectural Audit (LC-01 through LC-15 and Additional Findings)

| ID | Finding | Severity | Evidence & Root Cause | Implemented Correction | Remaining Limitations |
| --- | --- | --- | --- | --- | --- |
| LC-01 | Activity-owned authentication | High | `ui/workspace_dialog.py` instantiated `LichessOAuth`, account identity, `LichessChallenges`, `LichessGames`, `LichessGameHistory`, and `AccountEventService`. | Extracted `LichessAccountService` (`lichess/account_service.py`) owned by `LichessPlatform` (`lichess/sync_service.py`) and composed in `nvda_integration.py`. | `ChessDialog` retains the single active-board `OnlineGameSession`. |
| LC-02 | Duplicate account controls | Medium | `LichessAccountControls` rendered separate Connect/Disconnect panels inside Play Online and `OfficialBroadcastsDialog`. | Added `Activity.LICHESS_ACCOUNT` (`ui/account_dialog.py`) from the Main Menu; removed account panels from `OfficialBroadcastsDialog` and hid duplicate disconnect UI in Play Online when `LichessPlatform` is present. | Standalone legacy dialog construction retains compatibility fallback props. |
| LC-03 | Restoration tied to interactive login & offline token risk | High | Startup had no async restoration; validation failures were treated coarsely rather than preserving saved credentials offline. | Added `has_saved_credentials`, `validate_saved_account`, `OAuthTransientError`, `OAuthRevokedError`, `OAuthMissingScopeError` in `lichess/auth.py` and async startup restore in `LichessAccountService`. | Offline verification checks cached profile metadata until `/api/token/test` and `/api/account` succeed. |
| LC-04 | Shared cache owned by `ChessDialog` | High | `LichessDataCache` lived inside `ChessDialog` (`_lichess_cache`) and expired with dialog destruction paths. | Owned shared `LichessDataCache` and `PersistentLichessStore` inside `LichessPlatform` at plugin scope. | None for platform-managed activities. |
| LC-05 | Fragmented caching | High | Challenges allocated separate caches (`LichessChallenges`); broadcast and Arena had ad-hoc caching; ongoing games and completed-game exports lacked shared cache/repositories. | Unified cache/persistence across `ActiveGamesRepository`, `ChallengesRepository`, `CompletedGamesRepository`, `GameExportRepository`, `ArenaRepository`, and `BroadcastRepository`. | Arena `games` list stays memory-only (`persistent=False`, 15s fresh lifetime) due to high game churn. |
| LC-06 | Memory-only cache | High | `LichessDataCache` dropped all state on restart. | Implemented SQLite-backed `PersistentLichessStore` (`SCHEMA_VERSION = 1`, 32 MB LRU budget, WAL mode, corruption recovery). | Corrupted DB is moved aside cleanly to an empty fresh store rather than repairing partial pages. |
| LC-07 | Inconsistent stale-response protection | High | `broadcasts.py` wrote via direct `cache.put(...)` rather than `begin_refresh()` / `put_if_current()`, letting slow old responses overwrite newer data or account state. | Switched `broadcasts.py` to `begin_refresh`/`put_if_current` (while materializing `list_official` inside `gateway.execute()`) and added repository refresh generations + account-session fences. | Stream vs REST reconciliation retains explicit event fences in `ActiveGamesRepository` and `ChallengesRepository`. |
| LC-08 | No unified request deduplication | Medium | Refresh generations stopped stale commits but still fired duplicate HTTP calls across consumers. | Added `LichessApiGateway` with normalized `RequestIdentity` and single-flight in-flight sharing for `GET` reads + caller-scoped cancellation. | Non-idempotent mutations (`POST`/`DELETE`) intentionally remain excluded from deduplication. |
| LC-09 | Per-client locking and 429 cooldowns | High | Separate `LichessClient` and `AuthenticatedLichessClient` maintained isolated request locks and rate-limit deadlines; unauthenticated calls could ignore 429s from authenticated calls or vice versa. | Routed finite public and authenticated requests through `LichessApiGateway`'s shared cooldown timer, `rate_limit_cooldown`, and bounded concurrency (`max_concurrent_finite=1`). | Long-lived NDJSON/PGN streams intentionally open dedicated connections outside the finite scheduler while still respecting Retry-After on reconnect. |
| LC-10 | Incomplete completed-game discovery | High | `lichess/game_history.py` supported fetching a PGN stream or one game by ID, so users had to memorize game IDs. | Added incremental structured NDJSON metadata sync (`iter_user_game_summaries`), SQLite indexing/filtering (`CompletedGamesRepository`), and `MyGamesDialog`. | Filtering/searching operates locally over synchronized games; "Load older games" fetches earlier history explicitly. |
| LC-11 | Activity-dependent loading | Medium | Data was only fetched after entering dialogs and pressing manual buttons. | `LichessSynchronizationService.warm_up_startup()` restores credentials async, refreshes account data on verification, and fetches the public broadcast index at `WARMUP` priority. | Arena games require explicit/debounced tournament selection to avoid fan-out requests. |
| LC-12 | Unnecessary workspace construction | Medium | `nvda_integration.py` previously constructed `ChessDialog` solely to reuse OAuth/cache for Watch Live and Official Broadcasts. | Injected `LichessPlatform` services directly into `WatchLiveDialog`, `OfficialBroadcastsDialog`, `MyGamesDialog`, and `LichessAccountDialog` without constructing `ChessDialog`. | `WorkspaceHost` protocol remains supported if any caller still provides a host dialog. |
| LC-13 | Missing operation continuation | Medium | Protected broadcast actions failed while signed out and asked the user to retry manually after connecting. | `LichessAccountService.authorize_operation()` tracks `PendingOperationContext`, triggers browser OAuth once (single-flight), and replays non-mutating callbacks once verified (`is_mutation=False`). | Consequential mutations intentionally refuse blind post-login auto-replay and ask for explicit confirmation. |
| LC-14 | Fragmented refresh orchestration | Medium | Challenges, active games, Arena, broadcasts, and completed history all managed custom threads/flags differently. | Standardized repository `DataSnapshot` states (`freshness`, `synchronization_state`, `refresh_in_progress`, `last_error`), shared gateway scheduling, and account-event invalidation. | Live interactive gameplay/spectator/broadcast streams keep domain-specific sessions (`OnlineGameSession`, `SpectatorSession`, `BroadcastRoundSession`). |
| LC-15 | UI loading & data ownership | Medium | Dialogs held mutable lists and network state directly, risking list rebuilds or focus jumps during background sync. | Repositories own `DataSnapshot` state; UI controls subscribe and update rows via `AccessibleListAdapter` / incremental refreshes preserving focus and selection by ID. | `ChessDialog` still manages its legacy list adapters alongside platform subscriptions. |

### Additional UI & Concurrency Defects Fixed During Audit

1. `OfficialBroadcastsDialog`: missing `_search_generation` in `__init__` and late search result guards added; fixed stale generation comparisons.
2. `ChessDialog._poll_online`: skipped move feedback sounds when `initial_fen is None` (`"startpos"`); normalized initial board handling.
3. `ChessDialog._online_lists_refreshed`: removed unreachable dead code and wired account-service challenge/active-game repository updates.
4. `ChessDialog` challenge keep-alive & worker starvation: decoupled keep-alive waits from exhausting the shared worker pool.
5. Clean-EOF reconnect in `AccountEventService`: ensured list reconciliation refreshes run on clean stream reconnects.
6. Unhandled `PolicyError` in `_load_history_pgn` & unsupported-variant online start guards handled gracefully with explicit user feedback.
7. `WatchGameDialog._start_analysis`: fixed status label update ordering before asynchronous engine submission.
8. `nvda_integration.py`: fixed `_offline_dialog` reference during shutdown/coordinator checks.

---

## B. Lichess API Inventory

| Purpose | Method / Stream | Endpoint | Auth / Scope | Coordinator | Cache Policy | Persistence | Invalidation | Retry | Consumers |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Token inspection | `POST` | `/api/token/test` | Bearer batch | `LichessApiGateway` | None | None | Auth generation | Gateway (429 / transient) | `LichessAccountService` |
| Current account | `GET` | `/api/account` | Bearer | `LichessApiGateway` | `account_profile` (30m) | SQLite `account_profiles` (no token) | Account change / sign-out | Gateway | `LichessAccountService` |
| Revoke token | `DELETE` | `/api/token` | Bearer | `LichessApiGateway` | N/A | N/A | Clears `WindowsCredentialStore` | Bounded / single | `LichessAccountService` |
| Account events | `GET` (NDJSON) | `/api/stream/event` | Bearer | `AccountEventService` (`StreamRunner`) | None | None | Auth generation | `retry_policy` (clean EOF + 429) | `LichessAccountService`, `PolicyService`, Repos |
| Ongoing games | `GET` | `/api/account/playing` | Bearer | `LichessApiGateway` (`HIGH`) | `active_games` (20s display, never policy-cached) | Memory only (`persistent=False`) | `GAME_START`/`GAME_FINISH` + sync fence | Gateway | `ActiveGamesRepository`, `PolicyService` |
| Challenge list | `GET` | `/api/challenge` | Bearer (`challenge:read`) | `LichessApiGateway` | `challenges` (15s) | Memory only (`persistent=False`) | Challenge events & mutations | Gateway | `ChallengesRepository` |
| Create/accept/decline/cancel challenge | `POST` | `/api/challenge/*` | Bearer (`challenge:write`) | `LichessApiGateway` (non-dedup mutation) | Invalidates `challenges` | Memory only | Immediate mutation fence | No blind replay | `ChessDialog`, `LichessChallenges` |
| User game summaries | `GET` (NDJSON) | `/api/games/user/{user}` (`pgnInJson=false`, `opening=true`) | Bearer / Optional (`since`/`until`) | `LichessApiGateway` | `completed_games_recent` (3m) | SQLite `completed_games`, `game_sync_cursors` | `GAME_FINISH`, account clear | Gateway | `CompletedGamesRepository`, `MyGamesDialog` |
| Single game summary | `GET` | `/game/export/{id}` (`Accept: application/json`) | Bearer / Public | `LichessApiGateway` | Merges into completed index | SQLite `completed_games` | `GAME_FINISH` | Gateway | `CompletedGamesRepository` |
| Single game PGN | `GET` | `/game/export/{id}.pgn` (`Accept: application/x-chess-pgn`) | Bearer / Optional | `LichessApiGateway` | `game_export_pgn` (30d fresh / 365d retain) | SQLite `game_pgns` | LRU budget / Clear cache | Gateway | `GameExportRepository`, `MyGamesDialog`, `WatchLiveDialog` |
| Public user profile | `GET` | `/api/user/{username}` | Public | `LichessClient` | Short memory | None | None | None | Legacy/public lookup |
| Live Arena index | `GET` | `/api/tournament` | Public | `LichessApiGateway` | `arena_tournaments` (20s fresh / 1h retain) | SQLite `datasets` (`public`) | Force refresh / TTL | Gateway | `ArenaRepository`, `WatchLiveDialog` |
| Arena running games | `GET` (NDJSON) | `/api/tournament/{id}/games` | Public | `LichessApiGateway` | `arena_games` (15s) | Memory only | Tournament change / TTL | Gateway | `ArenaRepository`, `WatchLiveDialog` |
| Official broadcast index | `GET` (NDJSON) | `/api/broadcast?nb=100` | Public | `LichessApiGateway` | `official_broadcast_index` (5m fresh / 7d retain) | SQLite `broadcast_events`, `datasets` | TTL / manual refresh | Gateway | `BroadcastRepository`, `OfficialBroadcastsDialog` |
| Search broadcasts | `GET` | `/api/broadcast/search?q=...&page=...` | Bearer (`study:read`) | `LichessApiGateway` | `broadcast_search` (3m fresh / 1d retain) | SQLite `broadcast_search_pages` | Normalized query+page+account | Gateway | `BroadcastRepository` |
| Broadcast event detail | `GET` | `/api/broadcast/{id}` | Bearer (`study:read`) | `LichessApiGateway` | `broadcast_tournament_details` (10m fresh / 7d retain) | SQLite `broadcast_events` & `broadcast_rounds` | Refresh / manual | Gateway | `BroadcastRepository` |
| Broadcast round detail | `GET` | `/api/broadcast/-/-/{roundId}` | Bearer (`study:read`) | `LichessApiGateway` | `broadcast_round_details` (5m fresh / 7d retain) | SQLite `broadcast_rounds` & `datasets` | Live/completed transitions | Gateway | `BroadcastRepository` |
| Completed round PGN | `GET` | `/api/broadcast/round/{roundId}.pgn` | Bearer (`study:read`) | `LichessApiGateway` | `broadcast_completed_round_pgn` (7d fresh / 365d retain) | SQLite `datasets` | Only on finished round correction | Gateway | `BroadcastRepository`, `BroadcastRoundSession` |
| Live broadcast round stream | `GET` (PGN stream) | `/api/stream/broadcast/round/{roundId}.pgn` | Bearer (`study:read`) | `BroadcastRoundStreamService` (`StreamRunner`) | Authoritative live stream | None | Round/account generation | `retry_policy` (300s read timeout) | `BroadcastRoundSession`, `OfficialBroadcastsDialog` |
| Board online game stream | `GET` (NDJSON) | `/api/board/game/stream/{id}` | Bearer (`board:play`) | `OnlineGameSession` (`StreamRunner`) | Authoritative server state | None | Session lifecycle | `retry_policy` | `ChessDialog` |
| Public spectator game stream | `GET` (NDJSON) | `/api/stream/game/{id}` | Public | `SpectatorSession` (`StreamRunner`) | Authoritative 3-ply delayed state | None | Viewer lifecycle | `retry_policy` | `WatchGameDialog` |

---

## C. Final Application Architecture

- **Composition root (`nvda_integration.py` / `LichessPlatform` in `lichess/sync_service.py`)**: Instantiated once at plugin startup (using `globalVars.appArgs.configPath / "chessbeacon" / "lichess_cache.sqlite3"`), injected into Main Menu, `LichessAccountDialog`, `MyGamesDialog`, `ChessDialog`, `OfficialBroadcastsDialog`, and `WatchLiveDialog`, and gracefully closed during plugin `terminate()`.
- **Account lifecycle (`lichess/account_service.py`)**: Owns `AccountStateSnapshot` (`SIGNED_OUT`, `RESTORING`, `VERIFIED`, `TEMPORARILY_UNAVAILABLE`, `REVOKED_OR_INVALID`, `MISSING_PERMISSIONS`, `AUTHORIZING`, `DISCONNECTING`), monotonic `session_generation`, PKCE single-flight sign-in, non-blocking startup verification, the sole per-session `AccountEventService`, and contextual continuation via `authorize_operation()` (`PendingOperationContext`).
- **API gateway (`lichess/gateway.py`)**: Single entry point for finite Lichess HTTP requests (`RequestPriority`: `GAMEPLAY`, `RECONCILIATION`, `FOREGROUND`, `ACTIVE_REFRESH`, `WARMUP`, `PREFETCH`). Implements `max_concurrent_finite=1` priority scheduling, single-flight deduplication via `RequestIdentity` (excluding tokens), individual waiter cancellation, and shared finite HTTP 429 cooldown across public and authenticated paths.
- **Persistent storage (`lichess/persistent_store.py`)**: Thread-safe SQLite (`sqlite3`) store with `SCHEMA_VERSION = 1`, WAL mode, atomic `BEGIN IMMEDIATE` transactions (without `executescript()` auto-commit hazards), corrupt DB quarantine & recovery, normalized broadcast entities, account-partitioned `completed_games`/`game_pgns`/`game_sync_cursors`, non-secret `account_profiles`, and `_DEFAULT_MAX_BYTES = 32 * 1024 * 1024` LRU eviction. Clear downloaded data (`clear_downloaded_data`) excludes Windows Credential Manager tokens, active-game fair-play markers, settings, and user PGNs.
- **Repositories & synchronization (`lichess/repositories.py`, `lichess/sync_service.py`)**: `ActiveGamesRepository`, `ChallengesRepository`, `CompletedGamesRepository`, `GameExportRepository`, `ArenaRepository`, and `BroadcastRepository` publish immutable `DataSnapshot` projections combining `LichessDataCache`, `PersistentLichessStore`, account-generation fencing, and event reconciliation.
- **Fair-play protection (`policies/service.py`)**: Cached display datasets and offline restarts never clear `PolicyService` competitive-game restrictions. Signing out is blocked if an active competitive game is registered or unknown when unconfirmed, and persists `ChessBeacon/Lichess/ActiveGame` markers across restarts/sign-outs.
- **Activity navigation (`ui/main_menu.py`, `ui/navigation.py`)**: 10 top-level activities rendered immediately without blocking on network checks (`Continue a game`, `New offline game`, `Play online`, `My games`, `Watch an Arena game`, `Browse official broadcasts`, `Review a game or analyze a position`, `Lichess account`, `Settings`, `Help`).

---

## D. Dataset Policy Matrix

Keys configured in `DEFAULT_DATASET_POLICIES` (`lichess/repositories.py`):

| Dataset | Partition | Fresh Lifetime | Max Retention | Storage | Refresh Triggers | Invalidation Triggers | Stale / Offline Behavior | Policy Restrictions |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `account_profile` | Account ID | 1800 s (30 m) | 30 days | Memory + SQLite | Startup async restore, sign-in | Sign-out, revoked token (401), account switch | Displays `TEMPORARILY_UNAVAILABLE` cached username & preserves token | Token validation required for protected endpoints |
| `active_games` | Account ID | 20 s | None | Memory only | Warm-up, Play Online open, `GAME_START`/`GAME_FINISH`, reconnect | `GAME_FINISH` clears finished ID; generation switch | Surfaces previous snapshot clearly as stale/offline | **Never** authorizes engine or clears fair-play state |
| `challenges` | Account ID | 15 s | None | Memory only | Play Online open, account events | Challenge events, mutations, sign-out | Keeps last snapshot while marking sync error/stale | Mutations require verified scope & non-stale confirmation |
| `completed_games_recent` | Account ID | 180 s (3 m) | None (DB budget) | Memory + SQLite (`completed_games`) | Account verify, `MyGames` open, `GAME_FINISH`, `Load older` | Account clear, `GAME_FINISH` upsert | Immediately browsable & filterable offline | Complete history disclaimer until remote cursor exhausted |
| `game_export_pgn` | Account ID | 30 days | 365 days | Memory + SQLite (`game_pgns`) | Opening game if missing/expired | Account clear, LRU eviction | Opens locally in review workspace without network | Validated via `PGNReview.from_text` before persisting |
| `arena_tournaments` | `public` | 20 s | 3600 s (1 h) | Memory + SQLite (`datasets`) | Watch Live open, manual Refresh | TTL / explicit clear | Displays cached tournaments & explains refresh status | Read-only public discovery |
| `arena_games` | `public` | 15 s | None | Memory only | Debounced (300 ms) row focus or `Load games` | Tournament selection change, TTL | Retains last list on error while clear about state | Filtered to `status == "started"` |
| `official_broadcast_index` | `public` | 300 s (5 m) | 7 days | Memory + SQLite (`broadcast_events` + `datasets`) | Warm-up (`WARMUP`), Broadcast open | TTL, explicit Refresh | Immediately visible & locally filterable offline | Normalized events reused across index/search/recents |
| `broadcast_tournament_details` | `public` | 600 s (10 m) | 7 days | Memory + SQLite (`broadcast_events`, `broadcast_rounds`) | Opening event | Detail update / Refresh | Immediate cached rounds & metadata while refreshing | Detail fetch requires `study:read`; public preview shows partial badge |
| `broadcast_round_details` | `public` | 300 s (5 m) | 7 days | Memory + SQLite (`broadcast_rounds`, `datasets`) | Opening round | Stream correction / Refresh | Cached game summaries displayed immediately | Authoritative live stream takes precedence over cached details |
| `broadcast_completed_round_pgn` | `public` | 7 days | 365 days | Memory + SQLite (`datasets`) | Opening finished round without cache | Correction refresh / LRU eviction | Opens read-only review immediately with zero stream opened | Validated via `iter_broadcast_pgn_games` before storing |
| `broadcast_search` | Account ID | 180 s (3 m) | 86400 s (1 d) | Memory + SQLite (`broadcast_search_pages`) | Submitted remote query / page navigation | Account change, clear cache | Replays cached page immediately without re-fetching | Keyed by normalized `(query, page, account_id)` |

---

## E. User-Experience Report

- **Simplified Main Menu (`ui/main_menu.py`)**: Now exposes 10 clear entries including **My games** and **Lichess account**, displays centralized account state immediately on open (`MainMenuDialog.set_account_snapshot`), and never blocks menu opening on network calls.
- **Centralized Account Management (`ui/account_dialog.py`)**: Consolidates Sign in, Verify saved session, Cancel in-flight OAuth, Account details, and Sign out (guarded against active competitive games) into one dedicated screen. Redundant account panels were removed from `OfficialBroadcastsDialog` and hidden in `ChessDialog` when `LichessPlatform` is present.
- **My Games (`ui/my_games_dialog.py`, `application/my_games.py`)**: Browses locally synchronized Lichess games by formatted summary (`presentation/my_games.py`), filters locally without remote requests (opponent text, result, color, speed, rated/casual, variant, sort recent/oldest), clearly reports partial-history completeness status, loads older history incrementally (`Load older games`), opens selected games immediately from cached SQLite PGNs (reusing saved exports), exports PGNs, and preserves direct game ID entry optionally.
- **Automatic Loading & Offline Access**: Play Online, Official Broadcasts, Watch Live (including 300 ms debounced tournament game loading), and My Games render previously loaded/cached rows right away and refresh asynchronously without manual refresh gates. Manual **Refresh** buttons remain available optionally.
- **Focus, Selection & Speech Hygiene**: List controls update via `AccessibleListAdapter` / selection restoration by stable ID (`game_id`, tournament `id`, broadcast `id`), avoiding destructive full rebuilds or focus steals during background synchronization.

---

## F. File-Level Implementation Report

### Production Code (`addon/globalPlugins/accessibleLichess/`)

| File | Responsibility & Summary of Changes | Verification |
| --- | --- | --- |
| `accessible_lichess/__init__.py` | NVDA plugin & pure package exports preserved cleanly. | Architecture check, pytest |
| `nvda_integration.py` | Composition root: initializes `LichessPlatform` in `configPath/chessbeacon/lichess_cache.sqlite3`, runs `warm_up_startup()`, routes `My games` and `Lichess account` without instantiating `ChessDialog` for Watch Live/Broadcasts, shuts down cleanly on `terminate()`. | Architecture check, Ruff, UI boundary tests |
| `accessible_lichess/application/lichess_platform.py` | Immutable contracts (`RequestPriority`, `DataFreshness`, `SynchronizationState`, `DatasetPolicy`, `DataSnapshot`, `AccountAuthStatus`, `AccountStateSnapshot`, `CompletedGameSummary`, `CompletedGameFilter`, `CompletedGameSort`, `CompletedGameSyncCursor`, `PlatformMetricsSnapshot`), `validate_completed_game_id`, `filter_and_sort_completed_games`. | Pyright (`0 errors`), Ruff, unit tests |
| `accessible_lichess/application/my_games.py` | Framework-independent `MyGamesController` and `MyGamesState` handling local filtering, sorting, selection, completeness labeling, and cache-first PGN open. | Pyright (`0 errors`), Ruff, `test_my_games_and_history_sync.py` |
| `accessible_lichess/lichess/cache.py` | Extended `LichessDataCache` with hit/miss/stale-hit statistics (`stats()`) and explicit `clear()`. | Pytest, Ruff |
| `accessible_lichess/lichess/persistent_store.py` | Added `PersistentLichessStore` SQLite cache v1 with WAL, atomic `BEGIN IMMEDIATE` transactions, corruption recovery, account isolation, LRU eviction, normalized broadcast storage, completed game/PGN storage, and selective `clear_downloaded_data()`. | `test_persistent_store.py` (7 tests) |
| `accessible_lichess/lichess/gateway.py` | Added `LichessApiGateway` priority heap scheduler, `RequestIdentity` single-flight GET deduplication, caller cancellation, shared HTTP 429 cooldown, and telemetry. | `test_lichess_gateway.py` (4 tests) |
| `accessible_lichess/lichess/auth.py` | Separated saved credential checks (`has_saved_credentials`, `validate_saved_account`, `clear_saved_credentials`) and typed `OAuthTransientError`, `OAuthRevokedError`, `OAuthMissingScopeError`. | `test_lichess_auth.py`, `test_lichess_account_service.py` |
| `accessible_lichess/lichess/account_service.py` | Centralized `LichessAccountService` owning restoration, single-flight PKCE login, session generation, shared `AccountEventService`, continuation (`authorize_operation`), and fair-play sign-out guard. | `test_lichess_account_service.py` (4 tests) |
| `accessible_lichess/lichess/game_history.py` | Added `iter_user_game_summaries`, `parse_user_game_ndjson_summary`, `fetch_game_summary`, and gateway integration while keeping `iter_user_games_pgn` & `fetch_game_pgn`. | `test_my_games_and_history_sync.py`, integration scenarios |
| `accessible_lichess/lichess/broadcasts.py` | Added gateway support, `begin_refresh`/`put_if_current` stale-response protection, and eager NDJSON materialization inside `list_official` so 429s hit gateway cooldowns. | Existing broadcast tests, Scenario E |
| `accessible_lichess/lichess/games.py`, `challenges.py`, `tournament_watch.py` | Integrated `LichessApiGateway` and shared repository/cache contracts while keeping legacy constructor defaults intact. | Existing tests, integration scenarios |
| `accessible_lichess/lichess/repositories.py` | Added `ActiveGamesRepository`, `ChallengesRepository`, `CompletedGamesRepository`, `GameExportRepository`, `ArenaRepository`, `BroadcastRepository` with generation fences, stale-if-error, and event-driven reconciliation. | `test_lichess_platform_scenarios.py`, `test_my_games_and_history_sync.py` |
| `accessible_lichess/lichess/sync_service.py` | Added `LichessSynchronizationService` and `LichessPlatform` bundle with warm-up, account-verified sync, reconnect recovery, metrics snapshot, and `clear_downloaded_data`. | `test_lichess_platform_scenarios.py`, benchmark script |
| `accessible_lichess/presentation/my_games.py`, `presentation/account_status.py` | Concise accessible game/account status formatters (`format_completed_game_summary`, `describe_completed_game_details`, `format_account_summary_label`, `format_account_details_text`). | Ruff, unit tests |
| `accessible_lichess/ui/account_control_state.py`, `ui/account_dialog.py` | Shared state projection (`account_snapshot_status_label`) and centralized `LichessAccountDialog`. | Ruff, `test_ui_presentation_boundaries.py` |
| `accessible_lichess/ui/navigation.py`, `ui/main_menu.py` | Added `Activity.MY_GAMES` and `Activity.LICHESS_ACCOUNT` (10 entries), live account snapshot updates, and platform routing. | `test_ui_navigation.py`, `test_ui_presentation_boundaries.py` |
| `accessible_lichess/ui/my_games_dialog.py` | Accessible wx dialog for `MyGamesController` (local filter controls, sort choice, `AccessibleListAdapter`, open cached PGN, save PGN, game details, load older history, optional ID import). | Ruff, `check_architecture.py` |
| `accessible_lichess/ui/workspace_dialog.py` | Integrated `LichessPlatform` repositories & account service, auto-loading on Play Online, `Browse My Games…`, `Lichess account…`, `Clear downloaded cache…`, fixed `"startpos"` sound, dead code in `_online_lists_refreshed`, `PolicyError` on PGN load, keep-alive exhaustion, and clean-EOF reconnect refresh. | Full pytest suite, `check_architecture.py` |
| `accessible_lichess/ui/broadcast_dialog.py` | Removed duplicate account bar, wired `BroadcastRepository` immediate cached display + contextual `authorize_operation` continuation, fixed `_search_generation` initialization/stale checks. | `test_broadcast_retry.py`, `check_architecture.py` |
| `accessible_lichess/ui/spectator_dialogs.py` | Wired `ArenaRepository` cached display on open + 300 ms debounced game loading on tournament selection, wired `GameExportRepository` PGN lookup, fixed `_start_analysis` status ordering. | Existing spectator tests, `check_architecture.py` |

### Tests, Scripts & Documentation

- `tests/unit/test_persistent_store.py`, `tests/unit/test_lichess_gateway.py`, `tests/unit/test_lichess_account_service.py`, `tests/unit/test_my_games_and_history_sync.py`, `tests/integration/test_lichess_platform_scenarios.py`
- Updated `tests/unit/test_ui_navigation.py` & `tests/unit/test_ui_presentation_boundaries.py` for 10 menu activities and platform-injected constructor parameters.
- `scripts/benchmark_platform.py`
- Updated `README.md`, `docs/architecture.md`, `docs/ui_navigation.md`, `docs/keyboard_commands.md`, `docs/lichess_api.md`, and added `docs/lichess_platform_report.md`.

---

## G. Performance Report (Controlled Local Benchmarks)

Measured via `python scripts/benchmark_platform.py` (temporary SQLite DB on local Windows disk, 2,000 synthetic `CompletedGameSummary` entries + cached PGN, no network round-trips):

| Metric | Measured Result | Engineering Target | Notes |
| --- | --- | --- | --- |
| Warm platform + SQLite store initialization (`platform_startup_ms`) | 2.05 ms | < 200 ms | Includes SQLite open, schema verify, profile check; no blocking network wait |
| Load 2,000 persisted game summaries (`load_2000_games_ms`) | 10.22 ms | Indexed batch | Full `CompletedGameSummary` materialization from SQLite |
| Filter + sort 2,000 local games (`search_2000_games_ms`, `opponent_14`, `win`, `rapid`, matched 13) | 0.61 ms | < 100 ms | Pure SQLite + Python local filtering, zero network requests |
| Read + validate cached completed-game PGN (`open_cached_pgn_ms`, 12 plies) | 1.78 ms | < 300 ms | Local SQLite PGN read + `PGNReview.from_text` |
| Persistent SQLite DB size (`db_size_bytes`, 2,000 games + 1 PGN) | 782,336 bytes (~764 KB) | Bounded <= 32 MB | Managed by LRU byte budget |

---

## H. Testing & Verification Report

- `python -m pytest`: **1556 passed, 3 skipped** (`test_lichess_live_api.py` live network tests x2 and 1 local Stockfish binary test in `test_board_workspace.py`). Covers unit suites (`test_persistent_store.py`, `test_lichess_gateway.py`, `test_lichess_account_service.py`, `test_my_games_and_history_sync.py`), end-to-end integration scenarios A/B/C/E/F/G (`test_lichess_platform_scenarios.py`), existing controller/chess/engine/broadcast/UI suites, and fair-play policy regressions.
- `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`: **All checks passed** (0 errors).
- `python scripts/check_architecture.py --base-ref main`: **Architecture boundaries passed** (0 violations across package imports, UI/policy separation, and vendor exclusion).
- `python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application`: **0 errors, 0 warnings, 0 informations**.
- `scons` + `python scripts/validate_addon_package.py`: **Built and validated** `accessibleLichess-0.1.0.nvda-addon`.
- **Actual Lichess API evidence:** No live authenticated network calls or external rate-limit benchmarking calls were executed during this refactor; endpoint compatibility was audited from existing tested clients (`client.py`, `broadcasts.py`, `game_history.py`, `tournament_watch.py`), `docs/lichess_api.md`, and deterministic fake-transport mocks reproducing Lichess NDJSON/JSON/429 payloads.
- **Manual NVDA UX acceptance:** Not executed in this headless Windows Python environment (requires a running NVDA installation with real browser OAuth, Windows Credential Manager, Focus/Speech/Braille, and wx UI loop).

---

## I. Remaining Risks & Unverified Items

1. **Manual NVDA runtime acceptance (Section 43):** Real NVDA speech output, keyboard navigation across the 10-item Main Menu, `MyGamesDialog`, `LichessAccountDialog`, real browser PKCE loopback flow against `https://lichess.org`, Windows Credential Manager persistence across NVDA restarts, and wx background-refresh focus preservation remain unverified without a live NVDA instance.
2. **Dead silent-socket detection on infinite streams:** Preserved existing behavior (`account`, `game`, and `spectator` NDJSON streams have no short read timeout while broadcast PGN streams retain a 300-second read timeout).
3. **Partial vs complete local game history:** Local search filters only downloaded/cached games; older history beyond the synced cursor requires invoking **Load older games** (or `LoadOlderGames`).
4. **Broadcast & Arena live stream latency:** Arena spectators retain Lichess's 3-ply public stream delay; live official broadcast PGN chunks may lag the playing site.
5. **Pre-existing codebase Pyright items outside `application/`:** Full-repo Pyright checks outside `application/` still report missing external NVDA/`wx` runtime stubs as noted in `pyproject.toml`.
