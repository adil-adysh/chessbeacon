# Watch Lichess Game Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Follow test-driven development; run each targeted test before implementation.

**Goal:** Add a read-only Watch Game workflow with public Lichess streaming, independent historical navigation, existing UCI engine analysis, and accessible keyboard controls.

**Architecture:** Use a new public spectator client/stream and session/cursor. Keep the existing authenticated online-game session separate. The wx workspace reads immutable snapshots and applies them on the UI thread. Analysis reads the cursor's viewed FEN, checks the account-level active-game guard, and renders PV positions without mutating spectator history.

**Tech Stack:** Python 3.11+, bundled python-chess, injectable urllib transport, threading/events/queues, existing wx/NVDA UI, pytest.

## File map

- Create `accessible_lichess/lichess/spectator.py`: game ID/URL parsing, spectator metadata and FEN update validation, public stream/export client.
- Create `accessible_lichess/lichess/spectator_stream.py`: bounded worker stream lifecycle, reconnect, rate-limit, dedupe, status, snapshots.
- Create `accessible_lichess/sessions/spectator.py`: authoritative game snapshot, PGN-backed history, live/review cursor and engine position source.
- Modify `policies/capabilities.py` and possibly `engine/controller.py`: authorize standalone spectator searches only through LIVE_SPECTATOR plus account guard; provide non-owning analysis-controller cleanup for shared engine service.
- Modify `nvda_integration.py`: Watch Game entry, ID/URL workflow, accessible spectator workspace, timer polling, commands, PGN save, engine/PV speech and cleanup. Keep network and UCI work off UI thread.
- Modify `controller/commands.py`, `controller/keyboard.py`, `presentation/announcements.py`: `live`, `stop`, spectator history endpoints, current-view announcements, and documented command help.
- Create `tests/unit/test_lichess_spectator.py`, `tests/unit/test_spectator_stream.py`, `tests/unit/test_spectator_session.py`; extend command, keyboard, engine-policy, and UI-adapter tests where practical.
- Update `docs/architecture.md`, `docs/keyboard_commands.md`, and `docs/lichess_keyboard_compatibility.md` with delay, read-only behavior, and partial-history handling.

## Tasks

### 1. Public spectator parsing and client

- Add failing tests for valid 8-character game IDs, supported Lichess URLs, invalid IDs/URLs, opening event fields, FEN validation, move update fields, optional players/rating/time control, and public export request format.
- Run `python -m pytest tests/unit/test_lichess_spectator.py` and confirm expected missing-module failures.
- Implement the test-defined parser/model/client with injectable transport. The stream path must be `/api/stream/game/{id}`; export must request `application/x-chess-pgn`; no authenticated Board API method is exposed.
- Re-run focused tests and `tests/integration/test_lichess_client.py`.

### 2. Reconnectable spectator stream

- Add failing tests for keepalive/blank lines, duplicate opening/update/terminal events, bounded queue behavior, reconnect preserving session, 429 cooldown, cancellation closing the response, malformed schema, and terminal stream closure.
- Confirm red with `python -m pytest tests/unit/test_spectator_stream.py`.
- Implement worker-owned connection lifecycle and immutable published snapshots; on reconnect reconcile with a fresh authoritative export/stream state without fabricating a move sequence.
- Re-run stream and existing Lichess stream tests.

### 3. Independent live state and cursor

- Add failing tests showing that live advances do not move a review cursor, Return to Live selects the newest snapshot, move numbering reports full move and side-to-move, history is reconstructed only from a PGN whose final FEN matches the stream state, and FEN-only fallback exposes no guessed earlier positions.
- Confirm red with `python -m pytest tests/unit/test_spectator_session.py`.
- Implement locked session snapshot replacement and cursor navigation with stable position IDs/listeners.
- Re-run session/history tests.

### 4. Analysis policy and isolation

- Add failing tests for LIVE_SPECTATOR analysis when no account game is active, denial while any active competitive game exists, denial after account guard changes during search, result position ID preservation, cancellation when the viewed position changes, and no cancellation when the user is reviewing history as live moves arrive.
- Confirm red using new session tests and `tests/unit/test_engine_controller.py`.
- Implement the minimal spectator position source and safe engine-controller detach path using the existing `EngineService`; support existing MultiPV and `VariationNavigator` without creating a second UCI manager.
- Re-run focused engine and capability tests.

### 5. Accessible Watch Game workflow and documentation

- Add focused adapter-level tests for Watch Game entry routing, input normalization, `live`/`prev`/`next`/`stop`, no move submission surface, focus stability on worker updates, concise move/status speech, and PGN save enabled only with sufficient game data.
- Integrate an accessible ID/URL prompt and spectator workspace entry point in the current dialog, keeping the current UI refactor branch untouched. Use a wx timer to poll the worker queue and never move focus on an incoming update.
- Add `live` and `stop` through the existing typed command parser and shared semantic handler path; preserve board-focus scoping.
- Update user docs to state the three-ply delay, optional fields, partial-history behavior, spectator-only route, and active-game engine restriction.
- Run targeted tests, full `python -m pytest`, Ruff, `scons`, package validator, and `git diff --check`.

## Review focus

- Reconnection's opening FEN can jump ahead; never append guessed SAN/UCI history or replace a retained review position.
- Three-ply API delay means “latest available” is not the game's actual current position.
- An active competitive game on the account must disable analysis even when the user watches another game.
- Watcher must have no move-submission route and must not mutate offline/online game controllers.
- Closing the workspace must close the public response and stop the active shared-engine search without shutting down the parent engine service.
- The main-menu refactor is not merged into the base commit; use a narrow entry adapter without claiming its workflow is complete.
