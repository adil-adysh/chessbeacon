# ChessBeacon Engine Integration Design

## Intent

Add a local UCI engine for offline analysis and completed PGN review. Users configure an executable they installed themselves, hear up to three real engine lines in accessible notation, and explore those lines without changing the game board. Analysis must not be available in active competitive contexts.

## Goals and constraints

- Use bundled python-chess 1.11.2 and the existing ChessBeacon packages.
- Keep UCI process control independent of NVDA, wxPython, and Lichess networking.
- Run startup, search, reconfiguration, and shutdown away from NVDA's main thread; bound all waits.
- Require the existing engine recommendation capability at the controller boundary and cancel on context or position changes.
- Persist settings in NVDA's user configuration; do not bundle or download an engine.
- Keep live engine updates quiet; announce a concise result when a search finishes.

## Approaches

1. Wrap synchronous `SimpleEngine` calls in a single-worker executor and retain its stoppable analysis handle. This fits the bundled API, owns one process, and keeps the UI responsive; use this approach.
2. Use python-chess's asyncio protocol directly. This adds event-loop ownership and more shutdown complexity without improving this add-on's small interface.
3. Launch UCI with custom subprocess code. This duplicates protocol, parsing, and lifecycle behavior already provided by python-chess.

## Architecture

`engine/models.py` defines immutable configuration, status, error, analysis, and variation data. `engine/configuration.py` validates persisted user settings and executable paths. `engine/service.py` owns a single UCI process and a one-worker executor, with a stoppable search handle and bounded lifecycle operations. `engine/controller.py` checks `require_capability(ENGINE_RECOMMENDATIONS)` before every search and invalidates searches when the chess controller changes context or position. A small variation navigator derives a temporary board from the exact FEN snapshot. `nvda_integration.py` supplies labeled controls and dispatches worker completions through `wx.CallAfter` after checking the search and position identifiers.

Scores in stored results use White's perspective. Mate remains a mate score. UCI PV moves are replayed on a copy of the analyzed board to produce SAN. An engine without MultiPV yields one genuine line; no synthetic candidates are added.

## Non-goals and anti-goals

- No online engine-assisted gameplay, server integration, engine download, or bundled Stockfish binary.
- No speech for every UCI info update.
- No changes to the existing PR #1 fixes or unrelated working-tree edits.

## Validation

Mock the engine process and controllable analysis handle for service lifecycle, cancellation, errors, and MultiPV conversion. Test fair-play checks, stale results, and variation board isolation. Run pytest, Ruff, SCons, and package-content validation. NVDA dialog behavior remains subject to manual runtime testing.
