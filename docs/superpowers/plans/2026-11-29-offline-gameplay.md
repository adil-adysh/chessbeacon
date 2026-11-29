# ChessBeacon Offline Gameplay Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver complete offline ChessBeacon games against a UCI engine or a local human, with lifecycle, optional clocks, PGN persistence/review, and accessible NVDA workflows.

**Architecture:** A typed, immutable shared session contract carries snapshots, actions, move requests, and semantic events. `OfflineGameSession` owns authoritative chess/game state; a clock and UCI opponent controller are separate services; the existing board controller remains responsible for navigation and consumes session snapshots. NVDA/wx handlers marshal worker events to the UI thread.

**Tech Stack:** Python 3.11+, bundled python-chess 1.11.2, existing `EngineService`, pytest, Ruff, SCons, NVDA/wx.

**Spec:** `docs/superpowers/specs/2026-11-29-offline-gameplay-design.md`

## Global Constraints

- `python-chess` in `vendor/chess` remains the sole authority for chess legality, outcome, SAN/UCI, FEN, and PGN.
- Keep this branch strictly offline; do not add authentication, network gameplay, or edit online modules.
- No HTTP, UCI I/O, large parsing, or unbounded waits on NVDA's main/UI thread.
- Engine analysis is distinct from engine-opponent moves; never expose engine recommendations during active local-human games.
- Restore saved in-progress clocks paused; do not count time while the app is closed.
- Keep NVDA/wx imports in `nvda_integration.py`; session, clock, persistence, and engine behavior stays testable under regular Python.
- User game files stay outside the add-on installation directory; do not add runtime dependencies or generated artifacts.
- Existing board gestures, focus behavior, and `accessibleLichess` package/add-on identifiers remain compatible.

## Review Focus

1. **Old engine response after restart/undo/close:** session/revision IDs must reject it — test in Task 4.
2. **Claimable but non-automatic draw:** game remains active until explicit valid claim — test in Task 3.
3. **Malformed/multi-game PGN load:** active session remains intact and valid games remain selectable — test in Task 5.
4. **Engine fails at startup or returns no legal move:** game pauses with no board/history/result mutation and can retry — test in Task 4.
5. **Clock hits zero during move/undo/pause boundary:** exactly one terminal result and no later move — test in Tasks 2 and 3.

---

### Task 1: Define the shared session contract

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/sessions/__init__.py`
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/sessions/models.py`
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/sessions/base.py`
- Test: `tests/unit/test_sessions.py`

**Interfaces:**
- Produces `SessionType`, `SessionStatus`, `PlayerKind`, `SessionAction`, immutable `PlayerRole`, `SessionResult`, `ClockSnapshot`, and `SessionSnapshot` values.
- `SessionSnapshot` fields: `session_id: str`, `session_type: SessionType`, `position_revision: int`, `initial_fen: str`, `fen: str`, `move_uci: tuple[str, ...]`, `move_history: tuple[MoveRecord, ...]`, `white: PlayerRole`, `black: PlayerRole`, `turn: str`, `status: SessionStatus`, `result: SessionResult | None`, `actions: frozenset[SessionAction]`, `clock: ClockSnapshot | None`.
- `GameSession` exposes `snapshot`, `subscribe(listener) -> unsubscribe`, `request_move(uci: str, expected_revision: int, actor: PlayerKind = PlayerKind.HUMAN) -> str`, `perform_action(action: SessionAction) -> None`, and `close() -> None`.
- Every `SessionEvent` has `session_id` and `position_revision`; typed events cover move accepted/rejected, snapshot changed, game ended, clock warning/expiration, engine error, and session closed.

- [ ] **Step 1: Write failing immutable-model and event-subscription tests**
  - `test_session_snapshot_freezes_move_and_action_collections`
  - `test_event_unsubscribe_stops_future_delivery`
  - `test_snapshot_rebuilds_an_independent_board_with_move_stack`
- [ ] **Step 2: Run** `python -m pytest tests/unit/test_sessions.py -q`; expect missing-module failures.
- [ ] **Step 3: Implement the value models, `SessionEvent` types, and `GameSession` protocol.** `SessionSnapshot.to_board_state()` rebuilds from `initial_fen` and `move_uci`, returning an independent `BoardState` with python-chess-validated moves.
- [ ] **Step 4: Run** `python -m pytest tests/unit/test_sessions.py -q`; expect all three tests to pass.
- [ ] **Step 5: Commit** `feat: add shared game session contract`.

### Task 2: Implement offline settings and chess clock

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/offline/__init__.py`
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/offline/game_settings.py`
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/offline/clock.py`
- Test: `tests/unit/test_offline_settings.py`
- Test: `tests/unit/test_offline_clock.py`

**Interfaces:**
- `OpponentKind` (`HUMAN`, `ENGINE`), `PlayerColor` (`WHITE`, `BLACK`, `RANDOM`), and frozen `GameSettings(opponent, player_color, engine_options, engine_difficulty, initial_seconds, increment_seconds, auto_flip, white_name, black_name)`.
- `GameClock(initial_seconds: float, increment_seconds: float = 0, *, monotonic: Callable[[], float] = time.monotonic)` exposes `start(side)`, `switch_turn(next_side)`, `pause()`, `resume()`, `remaining(side)`, `snapshot()`, `restore(snapshot)`, and `flag_fallen() -> str | None`.

- [ ] **Step 1: Write failing settings validation and fake-clock tests**
  - `test_game_settings_rejects_invalid_time_and_engine_mode_without_engine`
  - `test_game_settings_random_color_uses_injected_choice_and_auto_flip_defaults_off`
  - `test_clock_charges_only_active_side_and_adds_increment_after_move`
  - `test_clock_pause_resume_and_restore_preserve_remaining_time`
  - `test_clock_reports_flag_fall_once_at_zero`
- [ ] **Step 2: Run** `python -m pytest tests/unit/test_offline_settings.py tests/unit/test_offline_clock.py -q`; expect failures for absent modules.
- [ ] **Step 3: Implement settings validation and a monotonic clock.** Clock values remain non-negative; pausing freezes the exact snapshot and restore does not start it.
- [ ] **Step 4: Run** the two targeted test files; expect all six tests to pass.
- [ ] **Step 5: Commit** `feat: add offline game settings and chess clock`.

### Task 3: Implement `OfflineGameSession`

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/sessions/offline.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/chess_core/board.py`
- Test: `tests/unit/test_offline_session.py`
- Test: `tests/unit/test_chess_core.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/sessions/__init__.py`

**Interfaces:**
- `OfflineGameSession(settings: GameSettings, *, session_id: str | None = None, random_color: Callable[[], bool] | None = None, monotonic: Callable[[], float] = time.monotonic, initial_fen: str | None = None)` implements `GameSession`.
- `request_move(uci, expected_revision, actor: PlayerKind = PlayerKind.HUMAN)` validates `expected_revision`, status, actor/turn ownership, UCI legality and promotion; it returns a request ID and emits an accepted/rejected event. Accepted moves update revision and snapshot exactly once. The constructor accepts `initial_fen` for validated PGN restoration and deterministic special-rule tests; the New Game UI always uses standard chess.
- `perform_action` handles `PAUSE`, `RESUME`, `RESTART`, `UNDO`, `RESIGN`, `CLAIM_DRAW`, and `CLOSE` where valid. Actions are exposed by the snapshot only when legal for the current session status/roles.
- `restore(snapshot, settings, ...)` is available to persistence and creates a paused session.

- [ ] **Step 1: Write failing lifecycle and chess-rule tests**
  - `test_session_starts_with_selected_color_and_engine_turn_when_human_is_black`
  - `test_random_color_chooser_is_deterministic_and_starts_engine_when_needed`
  - `test_local_human_session_accepts_both_turns_and_rejects_stale_revision`
  - `test_engine_role_cannot_move_as_human_and_engine_actor_can_move`
  - `test_session_accepts_castling_en_passant_and_each_promotion_choice`
  - `test_session_ends_on_checkmate_stalemate_and_insufficient_material`
  - `test_claimable_draw_stays_active_until_explicit_claim`
  - `test_claimable_draws_are_not_reported_as_automatic_game_over`
  - `test_resignation_pause_resume_restart_and_terminal_move_rejection`
  - `test_undo_removes_one_local_ply_and_restores_previous_snapshot`
  - `test_engine_game_undo_removes_human_and_engine_plies_together`
  - `test_clock_expiration_ends_once_and_rejects_later_moves`
  - `test_session_close_is_idempotent_and_rejects_later_moves` covers shutdown.
- [ ] **Step 2: Run** `python -m pytest tests/unit/test_offline_session.py -q`; expect failures for missing implementation.
- [ ] **Step 3: Implement authoritative state and transitions.** Use `BoardState`/bundled python-chess. Automatic results use `outcome(claim_draw=False)`; valid draw claims require `can_claim_draw()`.
- [ ] **Step 4: Run** `python -m pytest tests/unit/test_sessions.py tests/unit/test_offline_clock.py tests/unit/test_offline_session.py tests/unit/test_chess_core.py -q`; expect all session and automatic-draw tests to pass.
- [ ] **Step 5: Commit** `feat: implement offline game sessions`.

### Task 4: Add asynchronous engine-opponent requests

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/engine/opponent.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/engine/service.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/engine/models.py`
- Test: `tests/unit/test_engine_opponent.py`
- Test: `tests/unit/test_engine_service.py`

**Interfaces:**
- `EngineService.start_opponent_move(fen, options, difficulty, *, session_id, position_revision, callback) -> request_id` is separate from `start_analysis`; it uses python-chess `engine.play` on a worker and returns a typed `OpponentMoveResult`.
- `EngineOpponentController(session: OfflineGameSession, service: EngineService)` exposes `start_if_engine_turn()`, `cancel()`, `retry()`, and `close()`; it validates session ID, request ID, revision, game status, engine's turn and move legality before requesting session application.
- `EngineDifficulty` (`BEGINNER`, `EASY`, `MEDIUM`, `HARD`, `MAXIMUM`) resolves only advertised `UCI_LimitStrength`, `UCI_Elo`, and `Skill Level`; otherwise the search uses a bounded time limit and result reports the effective fallback.
- Analysis and opponent operations share one serialized UCI owner and cannot overlap. A paused computer game can be analyzed; an active local-human game cannot.

- [ ] **Step 1: Write failing fake-UCI tests**
  - `test_opponent_search_returns_a_legal_move_without_creating_analysis_variations`
  - `test_engine_strength_uses_advertised_options_and_bounded_fallback`
  - `test_engine_failure_pauses_game_and_retry_uses_a_new_request_id`
  - `test_cancelled_restart_and_stale_engine_responses_do_not_apply_moves`
  - `test_illegal_engine_response_is_rejected_without_state_mutation`
  - `test_stopping_opponent_search_cancels_uci_play`
  - `test_opponent_search_finishes_before_later_analysis_uses_engine`
  - `test_opponent_controller_is_inert_for_local_human_games`
- [ ] **Step 2: Run** `python -m pytest tests/unit/test_engine_opponent.py -q`; expect absent API failures.
- [ ] **Step 3: Implement the distinct engine-opponent search/callback path.** Cancellation, startup/search errors and result delivery stay bounded and off the UI thread; a failed search pauses without assigning a game result.
- [ ] **Step 4: Run** `python -m pytest tests/unit/test_engine_opponent.py tests/unit/test_engine_service.py tests/unit/test_engine_controller.py -q`; expect all targeted engine tests to pass.
- [ ] **Step 5: Commit** `feat: add asynchronous offline engine opponent`.

### Task 5: Save, load, resume, and review PGN

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/offline/persistence.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/chess_core/pgn.py`
- Test: `tests/unit/test_offline_persistence.py`
- Test: `tests/unit/test_pgn_collection.py`

**Interfaces:**
- `serialize_session(session, *, site: str = "ChessBeacon") -> str` writes one PGN including player names, result, termination, time control, and per-move remaining clock metadata when available.
- `parse_pgn_collection(text: str) -> tuple[LoadedGame, ...]` parses independent validated games without changing a session; `LoadedGame` contains `PGNReview`, headers, result, and resumability metadata.
- `resume_game(loaded_game, settings, ...) -> OfflineGameSession` accepts only unfinished, valid local games and restores them paused.
- `PGNReview` gains `seek(ply)` and retains an independent copied board; collection traversal does not collapse or mutate other games.

- [ ] **Step 1: Write failing PGN behavior tests**
  - `test_save_load_round_trip_preserves_moves_players_result_and_clock_metadata`
  - `test_load_collection_selects_games_independently_and_reports_malformed_entries`
  - `test_resume_unfinished_local_game_restores_paused_clock_and_full_move_stack`
  - `test_completed_or_unsupported_game_cannot_be_resumed`
  - `test_review_seek_and_return_do_not_mutate_live_session`
  - `test_failed_parse_leaves_active_session_unchanged`
- [ ] **Step 2: Run** `python -m pytest tests/unit/test_offline_persistence.py tests/unit/test_pgn_collection.py -q`; expect missing functions/failures.
- [ ] **Step 3: Implement serialization, collection parsing, resumability checks, and review seeking.** Parse into temporary values before any UI/session replacement; use python-chess PGN APIs and existing input validation.
- [ ] **Step 4: Run** `python -m pytest tests/unit/test_offline_persistence.py tests/unit/test_pgn_collection.py tests/unit/test_chess_core.py -q`; expect all targeted tests to pass.
- [ ] **Step 5: Commit** `feat: save resume and review offline PGN games`.

### Task 6: Connect sessions to board/controller state

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/game_controller.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/controller.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/engine/controller.py`
- Test: `tests/unit/test_game_controller.py`
- Test: `tests/unit/test_engine_controller.py`

**Interfaces:**
- `OfflineGameController(session, board_controller, engine_controller=None)` synchronizes immutable session snapshots into the view controller, routes move requests/actions, updates context, and unsubscribes/cancels on replacement/close.
- `ChessController.set_position_snapshot(snapshot: SessionSnapshot) -> None` rebuilds its display `BoardState`, preserves focus when possible, and notifies existing position listeners once per revision.
- `EngineAnalysisController` consumes a narrow `PositionSource` protocol (`fen`, `position_id`, `context`, `subscribe_position_changes`, `require_capability`) rather than requiring a concrete `ChessController`.
- For an active local-human session, the source exposes `ACTIVE_COMPETITIVE_GAME`; a paused engine-opponent session permits practice analysis.

- [ ] **Step 1: Write failing adapter and policy tests**
  - `test_game_controller_renders_only_accepted_session_revision`
  - `test_rejected_move_preserves_board_focus_and_move_origin`
  - `test_session_replacement_unsubscribes_old_events_and_closes_engine_request`
  - `test_human_game_denies_analysis_at_controller_boundary`
- [ ] **Step 2: Run** `python -m pytest tests/unit/test_game_controller.py -q`; expect missing integration failures.
- [ ] **Step 3: Implement the controller adapter and session-aware position source.** Board navigation stays local; authoritative game mutations go through `GameSession`.
- [ ] **Step 4: Run** `python -m pytest tests/unit/test_game_controller.py tests/unit/test_controller.py tests/unit/test_engine_controller.py -q`; expect targeted tests to pass.
- [ ] **Step 5: Commit** `feat: connect board controller to game sessions`.

### Task 7: Add accessible NVDA game workflows

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py` (dialog workflows and NVDA user configuration fields)
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/presentation/announcements.py`
- Test: `tests/unit/test_announcements.py`
- Test: `tests/unit/test_keyboard.py`

**Interfaces:**
- `ChessDialog` owns current session/coordinator and one bounded UI clock refresh timer; it marshals session/engine/PGN worker events with `wx.CallAfter`.
- Accessible dialog workflows: New Game settings (opponent, color/random, engine executable/strength, optional time/increment, auto flip); game controls (pause/resume, undo, resign, restart, claim draw, save, load/review); multi-game picker; return to current game.
- Game file parsing/writing runs off the UI thread. File destinations come from dialogs, outside add-on installation directories. Replacing an unsaved session asks Save/Discard/Cancel.
- Existing keyboard gestures and command-input behavior remain intact. Engine moves announce once and do not move focus. Status, last move, and clock are user-requested; no per-second speech.

- [ ] **Step 1: Write failing presentation/gesture behavior tests**
  - `test_game_announcement_reports_side_move_capture_check_and_terminal_result`
  - `test_clock_warning_is_concise_and_not_repeated_per_tick`
  - `test_game_actions_do_not_bind_keys_while_command_input_has_focus`
- [ ] **Step 2: Run** `python -m pytest tests/unit/test_announcements.py tests/unit/test_keyboard.py -q`; expect missing helpers/gesture behavior failures.
- [ ] **Step 3: Implement grouped dialogs/controls and event rendering in `nvda_integration.py`.** Keep engine search and PGN parse/write out of UI callbacks; preserve the existing 64-button board and focus.
- [ ] **Step 4: Run** the two targeted unit test files plus controller/UI-independent session tests; expect all to pass. Review NVDA UI code for worker callbacks, focus restoration, and shutdown cleanup.
- [ ] **Step 5: Commit** `feat: add accessible offline game controls`.

### Task 8: Document behavior and validate the add-on

**Files:**
- Modify: `README.md`
- Modify: `docs/architecture.md`
- Modify: `docs/keyboard_commands.md`
- Modify: `docs/engine_integration.md`
- Modify: `docs/nvda_accessibility_test_checklist.md`
- Test: `tests/unit/` and existing integration suite

**Interfaces:**
- Documentation describes the session API, offline game modes, controls, engine settings/fallback, clock save semantics, PGN workflows, fair-play boundary, and manual validation still required.
- No module/package/add-on ID changes and no new runtime dependency.

- [ ] **Step 1: Update the user/developer documentation and manual NVDA checklist.** Record that real NVDA and real Stockfish validation is pending unless actually observed.
- [ ] **Step 2: Run full tests** `python -m pytest`; expect all tests pass, including the 158-test clean baseline plus new regressions.
- [ ] **Step 3: Run Ruff** `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`; expect no diagnostics.
- [ ] **Step 4: Run build** `scons`; expect one add-on artifact.
- [ ] **Step 5: Run packaging validation** `python scripts/validate_addon_package.py`; expect the essential entries and no bytecode check to pass.
- [ ] **Step 6: Review branch diff/status and document exact validation, known limitations, and unverified NVDA/manual-engine checks.**
- [ ] **Step 7: Commit** `docs: document complete offline chess gameplay`.

If a real Stockfish executable is already installed in the environment, run one separate engine-opponent integration game using it and record its version and result. If none is available, report the real-engine check as skipped; mocked UCI tests are not evidence of real-engine behavior.
