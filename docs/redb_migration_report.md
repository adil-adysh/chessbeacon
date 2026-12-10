# ChessBeacon Persistent Storage Migration Report (`redb`) & NVDA Compatibility

Target branch: `feat/redb-persistent-storage` (branched from `feat/lichess-platform` ahead of `origin/main` `32c56c0b0fd88c19fd5eb2b1f5a7a33471a5b6a7`).

---

## A. `redb` & `pytz` Compatibility Report

| Property | `redb` (Native Persistent Store) | `pytz` (Broadcast Timezone Replacement) |
| --- | --- | --- |
| Selected version | `0.6.0` (uploaded `2026-11-20T03:58:12Z`) | `2026.6` |
| Upstream source | [cberner/redb](https://github.com/cberner/redb) (`crates/redb-python`), [PyPI `redb`](https://pypi.org/project/redb/) | [stub42/pytz](https://github.com/stub42/pytz), [PyPI `pytz`](https://pypi.org/project/pytz/) |
| Wheel artifact | `redb-0.6.0-cp312-abi3-win_amd64.whl` | `pytz-2026.6-py2.py3-none-any.whl` |
| Wheel SHA-256 | `ba63fdea183891033ebf3effbf11e19783977330b626d911440642044c109145` | `7fed3fee8fd6bd4a2b7b75a8d56021d0624127bf69bd5691f115db929ac570b3` |
| Python ABI / Arch | Stable ABI (`cp312-abi3`), `win_amd64` (`0x8664` PE), `Requires-Python >= 3.12` | Pure Python (`py2.py3-none-any`), bundles IANA `zoneinfo/` data files |
| Native DLL imports | `python3.dll`, `VCRUNTIME140.dll`, `KERNEL32.dll`, `ntdll.dll`, `bcryptprimitives.dll`, `api-ms-win-core-synch-l1-2-0.dll`, `api-ms-win-crt-runtime-l1-1-0.dll`, `api-ms-win-crt-heap-l1-1-0.dll` — all already supplied by NVDA 2026.x / Windows | None (pure Python) |
| License | `MIT OR Apache-2.0` (`LICENSE-APACHE`, `LICENSE-MIT` in `vendor/redb/` & `addon/doc/`) | `MIT` (`LICENSE.txt` in `vendor/pytz/` & `addon/doc/pytz-LICENSE.txt`) |
| Packaged size inside `.nvda-addon` | 2,071,125 bytes compressed / 9,017,022 bytes installed | 407,219 bytes compressed / 927,594 bytes installed |
| Full `.nvda-addon` size | `accessibleLichess-0.1.0.nvda-addon`: 3,291,836 bytes compressed / 12,273,498 bytes installed | — |

### Target NVDA Runtime Inspection (`C:\Program Files\NVDA`)

- **NVDA version:** `2026.3.1.58288` (`NVDA version 2026.3.1 AMD64`).
- **Embedded Python:** Python `3.13.17`, `python313.dll` (machine `0x8664`), `python3.dll` (Stable ABI present), `VCRUNTIME140.dll`.
- **Omitted stdlib modules in NVDA's `library.zip`:** Includes `sqlite3` (caused original `ModuleNotFoundError: No module named 'sqlite3'`) and `zoneinfo` (now replaced cleanly with vendored `pytz` + core `datetime` offsets/`astimezone()`).
- **Minimum NVDA compatibility impact:** Persistent `redb` caching requires **64-bit NVDA 2026.1+** (Python >= 3.12, `win_amd64`). On older 32-bit Python 3.11 NVDA versions (`2024.1`–`2025.x`), lazy `redb` loading inside `PersistentLichessStore._open_and_initialize()` catches `ImportError` without crashing plugin startup and degrades cleanly to in-memory caching.
- **Live NVDA probe results:** Standalone `redbProbe` global plugin executed two full runs inside live `NVDA version 2026.3.1 AMD64`, verifying import, DB create, write/commit/read/update/abort/delete, close/reopen persistence, concurrent background writers & readers, and clean `terminate()` / plugin reload (`REDB_PROBE: RUN1_ALL_CHECKS_PASSED` and `REDB_PROBE: RUN2_RELOAD_PERSISTENCE_PASSED`).

---

## B. Storage Architecture & RCA Fixes

- **Replacement architecture (zero SQLite):** `PersistentLichessStore` in `addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/persistent_store.py` owns the single per-application `redb` database handle (`<configPath>/chessbeacon/lichess_cache.redb`) plus an in-memory fallback backend for `:memory:` tests or runtime init failures. No other module imports `redb`, enforced by `scripts/check_architecture.py` (`redb-boundary`, `redb-top-level-import`, `sqlite-forbidden`).
- **Schema (`SCHEMA_VERSION = 1`, 11 typed `redb` tables):**
  1. `schema_metadata` (`str -> bytes`): version, `active_account_id`, `total_cache_bytes`, `completed_count:<account_id>`.
  2. `accounts` (`str -> bytes`): non-secret `account_profiles` JSON (zero tokens).
  3. `api_cache` (`str -> bytes`): `_ns_key(namespace, dataset_key)` -> JSON envelope with TTL & retention metadata.
  4. `cache_lru` (`str -> bytes`): `<16-hex ms>\x00<kind>\x00<item_key>` enabling `O(log N)` LRU eviction via `pop_first()`.
  5. `broadcast_events` (`str -> bytes`): normalized `BroadcastTournament` JSON preserving `COMPLETE` metadata over `PREVIEW` rows.
  6. `broadcast_rounds` (`str -> bytes`): round details + completed round PGN JSON keyed by `round_id`.
  7. `completed_games` (`str -> bytes`): `_ns_key(account_id, game_id)` -> `CompletedGameSummary` JSON.
  8. `games_by_date` (`str -> str`): `<4-hex len>:<account_id>\x00<inv_last_move_ms_hex>\x00<inv_created_ms_hex>\x00<game_id>` -> `game_id` (inverted 64-bit hex timestamps so forward B-tree `.range()` streams newest-first with ascending `game_id` tie-breaking in bounded `O(offset + limit)` I/O).
  9. `games_by_opponent` (`str -> str`): `<4-hex len>:<account_id>\x00<opponent_casefold>\x00<ts_hex>\x00<game_id>` -> `game_id`.
  10. `game_exports` (`str -> bytes`): `_ns_key(namespace, game_id)` -> 24-byte header (`>ddQ`: `fetched_at`, `last_accessed_at`, `byte_size`) + raw UTF-8 PGN bytes.
  11. `sync_checkpoints` (`str -> bytes`): per-account `CompletedGameSyncCursor` JSON.
- **Transactions, concurrency & recovery:** Write operations serialize cleanly under `self._write_lock` inside `with db.begin_write() as txn:`; any raised exception aborts the transaction atomically (verified for primary records + secondary indexes + sync checkpoints). Corrupt DB files move safely to `<db_path>.corrupt` and recreate; locked (`DatabaseAlreadyOpen`), permission-denied, future-schema, disk-full, or missing-extension errors preserve existing DB files intact, set `degraded_reason`, and fall back to memory (`backend_kind == "memory"`).

### Additional Runtime & Deadlock Bugs Resolved from `nvda.log` & Testing

1. **Public broadcast/Arena `TypeError` crash (`nvda.log` lines 64103 & 65322–65364):** `LichessApiGateway.public_client` previously passed 5-arg `urllib_request_transport` directly into 3-arg `LichessClient._open_request`, causing `/api/broadcast?nb=100`, `/api/tournament`, and `/api/tournament/{id}/games` to throw `TypeError: urllib_request_transport() missing 2 required positional arguments: 'method' and 'body'`. Fixed by adding default arguments `method="GET", body=None` on `urllib_request_transport`, adapting `self._public_client` in `gateway.py`, and catching `TypeError` in `TournamentDiscoveryService._run`.
2. **Auto-loading games in Watch Live & Official Broadcasts:** `WatchLiveDialog._show_tournaments` now auto-selects the first tournament and starts loading live games immediately on open; `OfficialBroadcastsDialog` highlights the first loaded event and auto-loads the default round's games when opening an event while authenticated.
3. **Lock-order deadlock (`account_service.py` / `repositories.py`):** Refactored `LichessAccountService` so listener notifications execute strictly after releasing `self._lock`, and moved `ActiveGamesRepository`'s `persist_policy_marker()` outside `self._lock` (verified with 10 consecutive stress iterations).
4. **Drop `zoneinfo` cleanly:** Replaced `zoneinfo` with vendored pure-Python `pytz` (`2026.6`) + `datetime.now().astimezone()` (`"LOCAL"`) / explicit UTC offsets in `broadcast_filters.py`.

---

## C. File-Level Summary

- **Production:**
  - [persistent_store.py](file:///D:/nvda-addons/lichess/addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/persistent_store.py): Replaced SQLite with transactional `redb` + graceful in-memory fallback.
  - [nvda_integration.py](file:///D:/nvda-addons/lichess/addon/globalPlugins/accessibleLichess/nvda_integration.py): Uses `lichess_cache.redb`, schedules idle warm-up after NVDA init, logs backend status, speaks once on degradation.
  - [lichess_platform.py](file:///D:/nvda-addons/lichess/addon/globalPlugins/accessibleLichess/accessible_lichess/application/lichess_platform.py) & [sync_service.py](file:///D:/nvda-addons/lichess/addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/sync_service.py): Expose `storage_backend` and `storage_degraded_reason` in `PlatformMetricsSnapshot`.
  - [transport.py](file:///D:/nvda-addons/lichess/addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/transport.py), [gateway.py](file:///D:/nvda-addons/lichess/addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/gateway.py), [tournament_watch.py](file:///D:/nvda-addons/lichess/addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/tournament_watch.py), [spectator_dialogs.py](file:///D:/nvda-addons/lichess/addon/globalPlugins/accessibleLichess/accessible_lichess/ui/spectator_dialogs.py), [broadcast_dialog.py](file:///D:/nvda-addons/lichess/addon/globalPlugins/accessibleLichess/accessible_lichess/ui/broadcast_dialog.py): Fixed `urllib_request_transport` 3-vs-5 arg mismatch + enabled automatic game loading on open.
  - [account_service.py](file:///D:/nvda-addons/lichess/addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/account_service.py) & [repositories.py](file:///D:/nvda-addons/lichess/addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/repositories.py): Fixed lock inversion deadlock.
  - [broadcast_filters.py](file:///D:/nvda-addons/lichess/addon/globalPlugins/accessibleLichess/accessible_lichess/application/broadcast_filters.py): Dropped `zoneinfo`, adopted vendored `pytz` + `datetime.astimezone()` / UTC offsets.
  - `addon/globalPlugins/accessibleLichess/vendor/redb/`, `vendor/pytz/`, `addon/doc/redb-LICENSE-*.txt`, `addon/doc/pytz-LICENSE.txt`: Vendored dependencies & license notices.
- **Tooling & Verification:** [vendor_dependencies.py](file:///D:/nvda-addons/lichess/scripts/vendor_dependencies.py), [check_nvda_runtime_compatibility.py](file:///D:/nvda-addons/lichess/scripts/check_nvda_runtime_compatibility.py), [check_architecture.py](file:///D:/nvda-addons/lichess/scripts/check_architecture.py), [validate_addon_package.py](file:///D:/nvda-addons/lichess/scripts/validate_addon_package.py), [benchmark_platform.py](file:///D:/nvda-addons/lichess/scripts/benchmark_platform.py), [pyproject.toml](file:///D:/nvda-addons/lichess/pyproject.toml), [.github/workflows/build.yml](file:///D:/nvda-addons/lichess/.github/workflows/build.yml).
- **Tests:** Updated [test_persistent_store.py](file:///D:/nvda-addons/lichess/tests/unit/test_persistent_store.py), [test_broadcast_filters.py](file:///D:/nvda-addons/lichess/tests/unit/test_broadcast_filters.py), [test_lichess_gateway.py](file:///D:/nvda-addons/lichess/tests/unit/test_lichess_gateway.py), [test_my_games_and_history_sync.py](file:///D:/nvda-addons/lichess/tests/unit/test_my_games_and_history_sync.py), [test_lichess_platform_scenarios.py](file:///D:/nvda-addons/lichess/tests/integration/test_lichess_platform_scenarios.py), and added [test_nvda_runtime_compatibility.py](file:///D:/nvda-addons/lichess/tests/unit/test_nvda_runtime_compatibility.py).

---

## D. `redb` Multi-Scale Benchmark Report

Measured via `python scripts/benchmark_platform.py` on Windows temporary `redb` storage:

| Dataset Scale | Startup (ms) | Seed Insert (ms) | Page 1 (50 rows, ms) | Page 2 (offset 50, ms) | Opponent Filter (ms) | Result+Speed Filter (ms) | 10 Inc. Inserts (ms) | 1 Update (ms) | Cached PGN Open (ms) | Shutdown (ms) | DB Size | Python Heap Peak Delta |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 games | 8.39 | 2.58 | 1.75 | 3.15 | 3.65 | 3.67 | 1.84 | 2.12 | 3.79 | 2.13 | 217,088 B | 174.1 KB |
| 1,000 games | 5.51 | 16.19 | 1.73 | 3.06 | 29.14 | 9.10 | 2.65 | 1.70 | 3.26 | 2.16 | 1,118,208 B | 215.9 KB |
| 10,000 games | 6.83 | 146.98 | 1.66 | 3.36 | 72.03 | 9.64 | 9.07 | 1.15 | 3.31 | 2.25 | 19,648,512 B | 244.0 KB |
| 50,000 games | 10.41 | 757.15 | 1.72 | 3.11 | 75.68 | 9.60 | 4.42 | 1.22 | 3.24 | 2.77 | 71,307,264 B | 242.8 KB |

---

## E. Validation & Live NVDA Verification

- `python -m pytest -q`: **1562 passed, 3 skipped** (2 live Lichess network tests + 1 Stockfish executable test).
- `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`: **All checks passed!**
- `python scripts/check_architecture.py --base-ref main`: **Architecture boundaries passed.**
- `python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application`: **0 errors, 0 warnings, 0 informations.**
- `python scripts/vendor_dependencies.py`: **Verified vendored `redb==0.6.0, pytz==2026.6` (11 files).**
- `python scripts/check_nvda_runtime_compatibility.py --require-nvda`: **NVDA runtime compatibility check passed** against installed `C:\Program Files\NVDA`.
- `scons` + `python scripts/validate_addon_package.py`: **Built & validated** `accessibleLichess-0.1.0.nvda-addon`.
- **Installed live NVDA check (`%TEMP%\nvda.log`):**
  - `Starting NVDA version 2026.3.1 AMD64`
  - `ChessBeacon persistent storage initialized: backend=redb degraded=False path=C:\Users\adilh\AppData\Roaming\nvda\chessbeacon\lichess_cache.redb`
  - `%APPDATA%\nvda\chessbeacon\lichess_cache.redb` written persistently (143,360 bytes), zero ChessBeacon/redb/pytz exceptions.

---

## F. Remaining Limitations

1. **NVDA MCP tools unavailable in this session:** Although `nvda-mcp-server` is configured on the host, the active Antigravity CLI session only mounted `flutter_dart-mcp-server`, `rea`, and `telegram`, so interactive UI gestures/speech traversal inside the live dialogs could not be driven via MCP in this session and remain verified by live plugin loading, `nvda.log` inspection, and headless integration suites.
2. **Pre-2026 32-bit NVDA versions (`2024.1`–`2025.x`):** `redb` `0.6.0` supports `win_amd64` and Python >= 3.12 (`cp312-abi3`); older 32-bit Python 3.11 NVDA installs fall back cleanly to in-memory caching without persistence.
3. **Live Watch Live & Broadcast game lists after fix:** The `urllib_request_transport` fix and UI auto-selection/loading changes are verified by unit tests (`test_gateway_public_client_adapts_5arg_request_transport`, `test_tournament_watch.py`, `test_broadcast_retry.py`), `redb` live initialization in NVDA, and `nvda.log` showing zero `TypeError`s on startup warm-up; interactive opening of Watch Live / Official Broadcasts in the live NVDA GUI after reinstalling awaits manual confirmation.
