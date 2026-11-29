# Accessible Lichess NVDA Add-on M0 Implementation Plan

## Files and responsibilities

- `addon/globalPlugins/accessibleLichess/accessible_lichess/`: board, coordinate, PGN, controller, policy, presentation and injectable Lichess client modules without NVDA imports.
- `addon/globalPlugins/accessibleLichess/`: NVDA global plugin wrapper, wx dialog and integration-only code.
- `addon/globalPlugins/accessibleLichess/vendor/chess/`: bundled python-chess 1.11.2 package and license.
- `tests/unit/`, `tests/integration/`: core, policy, controller and mocked transport coverage under regular Python.
- Root SCons/template files and `.github/workflows/build.yml`: build/package/lint checks on Windows, matching this user's addon pattern.
- `docs/`: usage, commands, architecture, API notes, limitations and live-broadcast roadmap.

## Tasks

### 1. Establish addon metadata and bundle chess dependency

- Create template build metadata and configuration, `.gitignore`, license and changelog.
- Vendor python-chess 1.11.2 with its license, verify the official PyPI sdist SHA-256, and confirm imports work from the addon globalPlugins path. The local package mirror does not offer this release.
- Add project pytest/ruff configuration and Windows CI for lint, pytest and SCons packaging.

### 2. Implement chess core with tests

- Add `Square`, `BoardState`, and PGN game navigation interfaces.
- Cover standard position, coordinate validation, both orientations, piece lookup, legal moves, SAN/UCI, check/mate/stalemate, FEN, PGN load, malformed PGN, and previous/next navigation.

### 3. Implement policy, controller and presentation

- Add explicit app mode and game context enums.
- Provide board selection, cursor movement, legal move listing, rank reading, orientation, FEN, and PGN navigation.
- Gate engine recommendation/external evaluation capabilities in the controller using policy context.
- Format semantic position/move events at minimal, standard and detailed verbosity; test no-op/repeated announcements as applicable.

### 4. Implement public Lichess client

- Define injectable HTTP transport, bounded timeout, user agent and typed timeout/HTTP/rate-limit/JSON/schema errors.
- Implement public `GET /api/user/{username}`, validate username/path encoding and response fields, and preserve `Retry-After` for 429.
- Mock success, malformed JSON/schema, HTTP errors, timeout and 429 in integration tests; do not perform a live request in automated tests.

### 5. Integrate keyboard-first NVDA dialog and plugin lifecycle

- Implement a documented `NVDA+Alt+C` script with wx `CallAfter` and exception containment.
- Implement accessible 64-square navigation, square lookup, piece/empty announcements, move inspection, rank listing, orientation, FEN, PGN open/step, and dialog cleanup.
- Keep all HTTP work outside NVDA event handlers and no background worker is started until requested.

### 6. Document and package M0

- Write user installation/build/test instructions and the command reference.
- Document the Lichess User-Agent, rate limits, 429 handling and future NDJSON-vs-PGN stream formats.
- Document current limitations and next live-broadcast milestone.
- Run pytest, lint, syntax/import checks that do not require NVDA, and SCons build/archive inspection. Clearly report NVDA-runtime checks not performed.

## Test commands

- `python -m pytest`
- `python -m ruff check .`
- `scons`
- `python -m zipfile -l accessibleLichess-<version>.nvda-addon`

## Review focus

- Invalid coordinate / off-board arrow navigation never accesses a nonexistent square.
- Invalid PGN cannot replace the current controller state with a partial game.
- PGN rewind restores the correct FEN and SAN sequence.
- HTTP 429 is surfaced without an automatic retry that could violate Lichess request guidance.
- The packaged archive contains the plugin, core modules, python-chess runtime files, and docs.
- NVDA callback exceptions are logged/contained; isolated tests do not imply NVDA runtime validation.

## Spec coverage

M0 offline board, PGN, speech/braille-compatible text, FEN, legal moves, tests, API request/error design, controller modes, fair-play boundary, package, docs and broadcast roadmap are covered. Online play, streaming implementation and MCP remain future work by design.
