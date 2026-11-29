# Official Broadcasts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an accessible Lichess official broadcasts browser with event search, round/game selection, live PGN following and read-only move review, separate from Arena Watch Live.

**Architecture:** A public index client discovers official tournaments and embedded rounds. Authenticated `study:read` search and round-PGN streaming use the existing OAuth/client transport. A cancellable worker parses whole-game PGN updates into immutable game snapshots; a new wx activity consumes snapshots on the UI thread and reuses the existing board/history presentation where possible.

**Tech Stack:** Python 3.11+, bundled python-chess, existing urllib transport/OAuth, worker threads, bounded queues, wxPython supplied by NVDA, pytest and Ruff.

**Spec:** `docs/superpowers/specs/2026-11-29-broadcast-round-browser-design.md`

## Global Constraints

- Official broadcast discovery remains separate from active Arena tournament browsing.
- Public discovery uses `GET /api/broadcast?nb=100` as NDJSON with no authorization; authenticated search and broadcast round PGN streams require OAuth `study:read` per current Lichess OpenAPI.
- Keep all HTTP and PGN parsing off NVDA's UI thread; marshal state changes through bounded queues and UI timers/`wx.CallAfter`.
- Close the owned HTTP response and worker on cancellation/close; no tight retries after HTTP 429.
- Do not expose move submission; account-wide engine fair-play rules remain in force.
- Use wx modal patterns: modal close calls `EndModal`; the owner calls `Destroy` after `ShowModal` returns.

## Review Focus

- A tournament or round with missing/malformed IDs, optional metadata or absent rounds must be skipped or reported without producing an unsafe URL; parser tests pin this.
- A stream update may repeat, reorder or truncate a PGN game; the current game revision must be monotonic and history must never claim moves beyond the newest valid PGN; stream/parser tests pin this.
- Cancellation may occur while the response blocks; closing the response must unblock the worker and no stale event may reach a destroyed dialog; service tests pin this.
- The signed-in account may have an older token missing `study:read`; the existing OAuth flow must request the new scope without logging or exposing tokens; OAuth tests pin this.
- Live updates may arrive while a user is reviewing an earlier move or a different game; focus and review cursor must remain stable; session/controller tests pin this.

## File Map

- `accessible_lichess/lichess/broadcasts.py`: immutable official tournament/round/game models, strict parsers, PGN update framing and stream DTOs.
- `accessible_lichess/lichess/client.py`: only if a small authenticated request helper is needed; preserve existing transport ownership.
- `accessible_lichess/lichess/broadcast_stream.py`: cancellable round PGN stream worker and immutable snapshot queue.
- `accessible_lichess/lichess/auth.py`: request and validate `study:read` alongside existing online scopes.
- `accessible_lichess/ui/navigation.py`: official broadcasts activity and accessible labels/help.
- `nvda_integration.py`: browser/game dialogs and plugin activity routing; no API/PGN business logic.
- `tests/unit/test_lichess_broadcasts.py`, `tests/unit/test_broadcast_stream.py`, `tests/unit/test_dialog_lifecycle.py`, `tests/unit/test_lichess_auth.py`, `tests/unit/test_ui_navigation.py`: deterministic regressions.
- `docs/keyboard_commands.md`, `docs/ui_navigation.md`, `docs/lichess_api.md`, `docs/nvda_accessibility_test_checklist.md`, `README.md`: usage, scope, limitations and acceptance evidence.

## Tasks

### Task 1: Modal dialog dismissal regression

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/dialog_lifecycle.py`
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py`
- Test: `tests/unit/test_dialog_lifecycle.py`

- [x] Write modal and modeless dismissal tests.
- [x] Run tests and observe expected missing-helper failure.
- [x] Implement modal `EndModal(wx.ID_CANCEL)` versus modeless `Close()` and use it for Watch Live Escape, button, shutdown and close-event paths.
- [x] Re-run tests, lint and live installed Watch Live close/reopen/focus checks after the final package is installed.

### Task 2: Broadcast models, parsing and client

**Files:**
- Create: `accessible_lichess/lichess/broadcasts.py`
- Test: `tests/unit/test_lichess_broadcasts.py`
- Optional modify: `accessible_lichess/lichess/client.py`

**Interfaces:** `BroadcastTournament(id, name, url, rounds, dates, description)`, `BroadcastRound(id, name, slug, url, ongoing, starts_at, finished_at)`, and `BroadcastGame(id, name, white, black, fen, last_move, status, pgn, revision)`. `LichessBroadcastClient.list_official(cancel_event) -> tuple[BroadcastTournament, ...]`; `search(query, page) -> tuple[BroadcastTournament, ...]` requires an authenticated client and uses `/api/broadcast/search`; IDs are validated before path interpolation.

- [x] Test valid/malformed/optional official NDJSON, embedded rounds, dates, and active/finished metadata.
- [x] Test search query encoding, OAuth client request path and response pagination shape.
- [x] Implement immutable models, strict parsers and client methods using injectable existing transports.
- [x] Run the new API tests and existing Lichess client tests.

### Task 3: PGN framing and round stream service

**Files:**
- Create: `accessible_lichess/lichess/broadcast_stream.py`
- Modify: `accessible_lichess/lichess/broadcasts.py`
- Test: `tests/unit/test_broadcast_stream.py`

**Interfaces:** `parse_round_pgn_updates(lines) -> Iterator[BroadcastGame]` frames each whole-game update; `BroadcastRoundStreamService(client, round_id, *, queue_capacity=...)` exposes `start()`, `drain_events(limit=...)`, `close()`, and cancellation. Events represent game upserts, progress/connection, completion and typed errors. Revisions increase per game; duplicate PGNs are ignored.

- [x] Test multiple PGNs in the initial response, repeated updates to one game, newly added games, headers/comments/blank lines and malformed PGNs.
- [x] Test worker-thread network/parsing, bounded queue behavior, cancellation while blocked, response closure, rate-limit failure and no stale post-close publication.
- [x] Implement round stream using `/api/stream/broadcast/round/{roundId}.pgn`, `Accept: application/x-chess-pgn`, and authenticated `study:read` client; never hold an ordinary request lock for the stream lifetime.
- [x] Run stream, transport and PGN tests.

### Task 4: OAuth scope and activity navigation

**Files:**
- Modify: `accessible_lichess/lichess/auth.py`
- Modify: `accessible_lichess/ui/navigation.py`
- Test: `tests/unit/test_lichess_auth.py`, `tests/unit/test_ui_navigation.py`

- [x] Test that authorization requests and token validation include `study:read`; missing scope triggers the existing authorization path and leaves invalid credentials unchanged.
- [x] Add an `OFFICIAL_BROADCASTS` activity with clear accessible name/help, preserving `WATCH_LIVE` as Arena only.
- [x] Run OAuth and navigation tests.

### Task 5: Accessible official broadcasts browser and game view

**Files:**
- Modify: `nvda_integration.py`
- Modify/create: UI-independent stream/session types only if required by tests from Tasks 2–3.

- [x] Add a browser with public event refresh, local filter, authenticated remote search, tournament list, rounds list, game list, status and explicit connection/authorization guidance.
- [x] Route selected rounds to one owned `BroadcastRoundStreamService`; update lists and game board on the UI thread without focus theft or repetitive move speech.
- [x] Reuse the current read-only board/history controls for a selected broadcast game, adapting the source at a clear boundary; keep cursor history independent from newer stream snapshots.
- [x] Bind Escape/Back/Close through tested modal dismissal, stop the round stream before the owner destroys windows, and restore focus to the selected round/game.
- [x] Verify disabled/missing study scope, no tournaments, no rounds, no games, malformed update and stream error messages remain usable.
- [x] Run focused UI-independent policy/navigation and stream tests.

### Task 6: Docs, full validation, build and live NVDA acceptance

**Files:**
- Modify: `README.md`, `docs/keyboard_commands.md`, `docs/ui_navigation.md`, `docs/lichess_api.md`, `docs/nvda_accessibility_test_checklist.md`.

- [x] Document separate Arena versus official broadcasts flows, required OAuth `study:read`, shortcuts, network limits and stream history behavior.
- [x] Run `python -m pytest`.
- [x] Run `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`.
- [x] Run `scons` and `python scripts/validate_addon_package.py`.
- [x] Install the resulting artifact after NVDA confirmation, restart if prompted, and verify add-on path/version in NVDA.
- [x] Live NVDA: search for World Chess Championship, inspect round/game names and focus/speech; follow an available broadcast game, review moves, return to latest, Escape/Back, close/reopen, and inspect add-on logs. Record when no championship/live round is currently published.
- [x] Run `git diff --check`, inspect final diff/status, and report branch/PR and all evidence/limitations.
