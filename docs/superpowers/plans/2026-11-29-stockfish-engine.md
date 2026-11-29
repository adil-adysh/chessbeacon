# Stockfish Engine Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add reliable, accessible local UCI analysis for offline ChessBeacon positions while prohibiting engine recommendations in competitive contexts.

**Architecture:** Keep python-chess process management in an NVDA-independent engine service, invoke it through a fair-play checked controller, and integrate asynchronous completion and isolated PV navigation into the existing dialog.

**Tech Stack:** Python 3.11+, bundled python-chess 1.11.2, threading/concurrent.futures, NVDA config, wxPython, pytest, Ruff, SCons.

**Spec:** `docs/superpowers/specs/2026-11-29-engine-design.md`

## Global Constraints

- Default MultiPV is 3 and allowed values are 1 through the advertised engine maximum.
- Stored scores use White's perspective; mate remains explicit.
- No third-party executable is bundled or downloaded.
- No analysis is permitted in `ACTIVE_COMPETITIVE_GAME`.
- No UCI, filesystem, process, or wait operations run on the NVDA UI thread.
- Do not rename existing packages or replace the bundled chess library.

## Review Focus

- A competitive context is rejected before any engine process starts; test a direct controller call.
- Cancellation reaches the active UCI search and a later search cannot receive an older result; test with a blocking fake handle.
- Reconfiguration and shutdown cannot orphan the engine; test one process owner and bounded cleanup.
- Missing optional UCI data and engine MultiPV limits never produce invented lines; test incomplete and single-line output.
- Browsing a PV cannot mutate the current PGN or offline board; test temporary board isolation and restore.

---

### Task 1: Immutable engine models and preference validation

**Files:** create `engine/__init__.py`, `engine/models.py`, `engine/configuration.py`; test `tests/unit/test_engine_models.py`, `tests/unit/test_engine_configuration.py`.

**Interfaces:** `EngineOptions(path, threads=1, hash_mb=64, multipv=3, time_limit=2.0, depth_limit=None, pv_length=12, verbosity="standard")`; `AnalysisStatus`; `EngineErrorInfo`; frozen `Variation`; frozen `AnalysisResult`; and a path/options validator that checks executable file, numeric bounds, and path normalization.

- [x] Write tests for frozen result shapes, valid defaults, invalid paths/options, and time-vs-depth limits.
- [x] Run focused tests and confirm expected missing-symbol failures.
- [x] Implement models and validation without importing NVDA.
- [x] Run focused tests; confirm pass.

### Task 2: Single-process UCI engine service

**Files:** create `engine/service.py`; test `tests/unit/test_engine_service.py`.

**Interfaces:** `EngineService.configure_engine(options)`, `start_analysis(fen, options, *, position_id, callback) -> search_id`, `stop_analysis()`, `get_analysis_status()`, and `shutdown(timeout=...)`. Inject the python-chess engine factory for tests.

- [x] Write fake-engine tests for readiness, configuration, one owned process, analysis completion, centipawn/mate scores, SAN replay, absent optional info, missing MultiPV, startup/search failures, reconfiguration, and shutdown.
- [x] Add a blocking fake search test proving stop invokes the real analysis handle's stop method.
- [x] Run focused tests and verify failure before implementation.
- [x] Implement one-worker lifecycle with bounded startup/search/shutdown, state transitions, callback payload identifiers, and structured errors.
- [x] Run focused tests; confirm pass.

### Task 3: Capability-checked controller and stale-result invalidation

**Files:** create `engine/controller.py`; modify `controller/controller.py`; test `tests/unit/test_engine_controller.py`.

**Interfaces:** `EngineAnalysisController(chess_controller, service)`; controller start, stop, context-change, position-change, and shutdown methods. All start calls check `require_capability(Capability.ENGINE_RECOMMENDATIONS)` first.

- [x] Test offline/review allow, competitive deny before factory invocation, context transition cancellation, position/search id invalidation, and rapid successive starts.
- [x] Run tests red, then add the controller boundary and invalidation hooks for move and PGN navigation.
- [x] Run focused tests; confirm pass.

### Task 4: Isolated PV navigation

**Files:** create `engine/variation.py`; test `tests/unit/test_engine_variation.py`.

**Interfaces:** `VariationNavigator(fen, variation, position_id)` with selected variation, current ply, SAN move stepping, temporary board access, square descriptions, and stale-position rejection.

- [x] Test forward/backward boundaries, square inspection on temporary positions, restoration by discarding the navigator, and stale PV rejection.
- [x] Run tests red, implement using `chess.Board(fen)` copies and legal UCI replay, then run focused tests.

### Task 5: NVDA controls and thread-safe speech

**Files:** modify `nvda_integration.py`; test pure presentation/callback helpers in `tests/unit/test_engine_presentation.py` where feasible.

- [x] Add NVDA configuration defaults for path, threads, hash, MultiPV, time/depth, verbosity; read/write only user config.
- [x] Add accessible engine settings, browse, start, stop, status, candidates, PV navigation, square inspection, and return controls to ChessDialog.
- [x] Dispatch worker completions with `wx.CallAfter`; reject callbacks whose dialog, search ID, position ID, or context is stale.
- [x] Ensure dialog close and plugin termination stop searches and schedule bounded engine shutdown off the UI thread.
- [x] Add/refresh concise speech formatting for minimal, standard, and detailed verbosity without speaking each update.
- [x] Run focused tests, Ruff, and static package checks.

### Task 6: Documentation, build, and pull request

**Files:** modify `README.md`, `docs/architecture.md`, `docs/keyboard_commands.md`, `docs/roadmap.md`; create `docs/engine_integration.md`.

- [x] Document external Stockfish install/path setup, other UCI engines, MultiPV/evaluation, variation controls, fair-play boundary, limitations, and licensing.
- [x] Document manual NVDA tests without claiming they ran.
- [x] Run `python -m pytest -q`, `python -m ruff check .`, `scons`, and `python scripts/validate_addon_package.py`.
- [x] Inspect archive contents and git diff; commit only feature-branch changes.
- [x] Rebase on merged main, push feature branch, and open draft PR #3 based on main.
