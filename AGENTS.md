# AGENTS.md — ChessBeacon contributor and coding-agent guidance

## Purpose and current scope

ChessBeacon is a keyboard-first chess add-on for the NVDA screen reader. The repository is [adil-adysh/chessbeacon](https://github.com/adil-adysh/chessbeacon). Its current implementation includes offline chess, PGN review, local UCI engine analysis, authenticated standard Lichess gameplay, read-only spectating of active Arena tournament games, and a separate Lichess official-broadcast browser. Preserve offline functionality as other online features evolve; broadcast browsing remains separate from Watch Live's Arena flow.

**Names in the code are not fully rebranded:** the NVDA global-plugin package and installed add-on ID are currently `accessibleLichess`, its pure-Python package is `accessible_lichess`, and the artifact is `accessibleLichess-*.nvda-addon`. ChessBeacon is the product/repository name. Do not rename import paths or the manifest ID incidentally; coordinate changes across imports, SCons, packaging checks, docs, and upgrade compatibility.

## Before editing

1. Read `README.md`, `docs/architecture.md`, `docs/keyboard_commands.md`, and the relevant code/tests.
2. Check `git status`, branch, remote, and open GitHub PRs before changing files. There may be concurrent work (notably audit fixes); determine whether changes were merged or should be based on another branch. Do not overwrite or duplicate them.
3. Understand the smallest relevant module boundary, write or update regression tests, then implement.
4. Use a task-specific branch; do not force-push, commit to `main`, merge PRs, publish releases, or push unreviewed changes unless specifically authorized. Never commit credentials or generated artifacts.
5. Distinguish observed behavior, test evidence, and assumptions. Do not claim NVDA runtime success solely from pytest or a successful package build.

## Repository map (existing M0)

- `addon/globalPlugins/accessibleLichess/__init__.py`: NVDA global-plugin entry point; adds bundled `vendor` to Python's import path and lazily exposes `GlobalPlugin`.
- `addon/globalPlugins/accessibleLichess/nvda_integration.py`: NVDA script, wx dialog, keyboard events, accessible square controls, speech calls, dialog lifecycle. **NVDA/wx only here or in future UI adapters.**
- `addon/globalPlugins/accessibleLichess/accessible_lichess/chess_core/board.py`: `BoardState`, `SquareInfo`, `MoveRecord`, validation, legal moves, FEN, SAN/UCI, move recording.
- `.../chess_core/pgn.py`: `PGNReview`, parsing/validation, mainline seek and previous/next.
- `.../controller/controller.py`: `ChessController`, `AppMode`, square selection, orientation, navigation, PGN state, capability enforcement.
- `.../engine/`: UCI engine models, configuration, asynchronous process ownership, fair-play controller, temporary-board variation navigation. Engine results are spoken by `presentation.engine_feedback`, not by engine modules. Read `docs/engine_integration.md` before changing engine behavior.
- `.../controller/commands.py`: parsed board-command grammar (`b`, `p`, `s`, game-information commands, analysis commands); keep input validation separate from wx handlers.
- `.../presentation/announcements.py`: square, clock, result and game-status speech; re-exports `Verbosity` from `move_speech`.
- `.../presentation/move_speech.py`: the one move-wording authority, from `MoveRecord` facts or SAN text.
- `.../presentation/engine_feedback.py`: the one engine presenter (choice, evaluation, line, advanced details, friendly errors); callers pass the analysed root FEN.
- `.../presentation/line_document.py`: renders `MoveDocument` as NVDA HTML, plain text and numbered SAN.
- `.../presentation/position_subject.py`: which position last-move/capture feedback describes.
- `.../presentation/move_confirmation.py`: confirmed online move identity by submission index.
- `.../policies/capabilities.py`: `GameContext`, `Capability`, `PolicyError`, `capability_allowed`.
- `.../lichess/client.py`, `transport.py`: injectable synchronous urllib HTTP transport, OAuth-authenticated Board API, public user lookup, official-broadcast discovery/detail/PGN endpoints, and NDJSON stream primitive.
- `.../lichess/online_session.py`, `streams.py`: server-authoritative online state, immutable snapshots, request-specific pending moves, reconnect/reconciliation, and bounded account/game event queues. `.../sessions/broadcast_round.py` owns confirmed official-broadcast round history and stream lifecycle. Stream workers must never mutate controller or wx state; the dialog timer applies snapshots on the UI thread.
- `.../vendor/chess/`: vendored python-chess (README identifies 1.11.2), including license/attribution. Do not edit vendor code for product logic.
- `tests/unit/`, `tests/integration/`: pytest tests without requiring the NVDA runtime; integration tests currently use mocked HTTP.
- `buildVars.py`, `sconstruct`, `site_scons/`, `manifest.ini.tpl`: SCons add-on packaging and manifest.
- `scripts/validate_addon_package.py`: checks essential archive entries, manifest, and absence of bytecode.
- `.github/workflows/build.yml`: Windows tests, Ruff, SCons build, archive validation, artifact upload.
- `docs/`: architecture, shortcuts, API notes, roadmap, and design/implementation plans.

Some documentation may lag the code (for example the architecture prose refers to a list box while the current dialog implements 64 buttons). Trust inspected runtime code over stale descriptions, then update docs alongside changes.

## Architectural rules

- **Chess core is authoritative for chess rules.** Use bundled `python-chess` for legality, turn, castling, en passant, promotion, PGN/FEN, and SAN/UCI. Do not write a second chess rules engine.
- **Controller owns user/application state.** UI forwards actions; chess, network, and engine services should expose small, typed, independently testable interfaces. Do not mutate controller/board internals from wx event handlers where a controller command can be added.
- **Online session ownership.** `OnlineGameSession` owns its authoritative chess state and immutable snapshots. Only the UI coordinator applies snapshots to `ChessController`; revisions are monotonic across reconnects and the controller rejects stale snapshots. Preserve server UCI history so last-move/capture details survive updates. Online history navigation is a separate cursor and historical positions cannot submit moves.
- **Presentation is separate from state.** Keep structured move/position data independent of spoken strings. Do not make parsing of speech output part of game logic.
- **Offline-first.** No login, network connection, AI service, or Stockfish executable should be required to open a board or review PGN.
- **NVDA responsiveness is mandatory.** Never perform HTTP, blocking stream reads, UCI engine I/O, large parsing, or unbounded waits on NVDA's main/UI thread. Marshal UI changes through documented wx/NVDA mechanisms; stop workers and close sockets/processes on shutdown. The permanent thread-responsibility and process-safety contract is in `docs/architecture.md` under "NVDA responsiveness and process-safety contract"; new workers, dialogs and timers must comply with it.
- **Resource ownership.** Model cancellation, bounded timeouts, reconnection, errors, and stale-event rejection explicitly. For an online game, the Lichess server—not a speculative local push—is authoritative for move acceptance, clocks, and results.
- **Position readiness is separate from lifecycle.** An activity may be active before its first position exists, and it stays active after a failed load. `BoardWorkspaceSession.availability()` must answer without a position; `snapshot()` raises `PositionUnavailable` rather than fabricating a board, and `close()` publishes `WorkspaceClosed(workspace_id, revision)` without reading the source. Rendering must never discover availability by requesting a missing position. Source replacement is transactional: `prepare_source()` validates without side effects, `commit_source()` installs, and `set_position_source()` returns the previous binding for retirement. See `docs/position_readiness.md`.
- **Workspaces have an explicit lifecycle.** `application.workspace_lifecycle.WorkspaceLifecycle` owns `CREATED → STARTING → ACTIVE ⇄ SUSPENDED`, `FAILED` restart and `CLOSING → CLOSED`. Construction allocates only; `show()` starts or resumes and then reconciles activation (preferences, configuration, permissions, invalidated analysis, rendering, focus); `hide()` suspends; retirement begins closing before any release. A closed cached workspace must never be presented. See `docs/workspace_lifecycle.md`.
- **Activity-to-workspace mapping has one owner.** `application.activity_registry.ActivityRegistry` maps activities to workspace slots, caches one workspace per slot and centralizes retirement. Do not reintroduce independent dialog pointers or infer an activity's workspace from a page or mode. A destroyed workspace must be dropped from its slot; termination stops every cached workspace once and clears the registry. See `docs/activity_navigation.md`.
- **The displayed position has one resolver.** `application.displayed_position.resolve_display_position` owns the preview → analysis branch (Analyze only) → override → source precedence and the displayed cursor identity. Dialogs supply facts, not their own precedence logic; board construction may keep the displayed subject's move stack for last-move feedback. Do not reconstruct a parallel board position in a UI handler.
- **Shared analysis behavior has one implementation.** Dispatch commands through `BoardWorkspaceSession`; use `execute_engine_toggle` for the Analyze/Stop control, `resolve_escape_action` for Escape precedence and `CapabilityProbe` for allow/denial checks. Do not copy a command decision into a second dialog or cache an authorization result. See `docs/analysis_behavior.md`.
- **Borrowed services are never closed by consumers.** The global plugin owns the shared `AnalysisJobManager` and closes it once during termination; a workspace cancels only its own jobs and closes a manager only when it created it privately. Retirement code attempts every cleanup step even when an earlier step fails.
- **Account-wide fair play.** Track all active competitive game IDs, including correspondence. Engine access remains disabled until authoritative account/game state confirms every active game has ended. Protect this state across dialog/add-on restart. Do not let board switching, PGN import, keyboard shortcuts, command parsing, or direct engine APIs bypass capabilities.
- **No hidden workarounds.** Fix issues at the appropriate boundary; avoid placeholder functionality, excessive abstractions, or broad unrelated refactors.

## Accessibility contract

- Keyboard-only use is a primary acceptance criterion; support NVDA speech and meaningful accessible labels/names, and do not preclude braille.
- The global opening gesture is `NVDA+Alt+C`. See `docs/keyboard_commands.md` for the current complete gesture set. Do not assign shortcuts that silently steal keys from text controls or other applications.
- Preserve 64-square orientation, correct square/piece names, spatial arrow navigation, nonvisual move selection, and usable focus restoration. Test both board orientations.
- Handle all legal move types, especially **four promotion choices**, castling and en passant. Announce last move, captures, check, terminal status and errors accurately.
- Minimize unsolicited speech, avoid duplicate announcements, keep labels up to date after moves, and preserve user focus after notifications. Provide concise and detailed modes rather than flooding speech.
- Keep board shortcuts scoped to board focus. The separate command field and other wx controls must retain their own typing and native keyboard behavior. Track Lichess compatibility and unsupported contexts in `docs/lichess_keyboard_compatibility.md`.
- Use Lichess Blind Mode as a **behavioral reference**, not a requirement to copy its entire shortcut scheme: https://lichess.org/page/blind-mode-tutorial.
- UI behavior, actual screen-reader output, focus and key interception must be validated manually under a running NVDA installation; pure Python tests cannot prove accessibility.

## Lichess/network rules for future work

- Verify every endpoint, OAuth scope, request/response schema and streaming behavior against current https://lichess.org/api before implementation. Do not assume that public broadcast metadata implies unrestricted round PGN access.
- Keep requests away from NVDA UI callbacks. Use injectable transports and deterministic fake responses in tests. Preserve cancellation and resource cleanup.
- Watch the existing client: its request lock covers the lifetime of a streaming response; do not reuse that structure unchanged for concurrent account event + game streams. Design connection ownership and request serialization intentionally.
- Reconcile `gameFull`/`gameState` and server-confirmed move history, deduplicate after reconnect, handle pending/rejected moves, challenges, results, draw offers, resign/abort, promotions, and clocks.
- Respect Lichess rate limits and error responses, including cooldown after HTTP 429. Do not busy-loop or spam retries.
- OAuth secrets belong in appropriately protected user configuration, never in repository files, logs, URLs, or add-on installation folders.

### Live clock and move regression checks

- Keep clock authority source-specific. The authenticated Board API supplies online clocks in milliseconds. Public Arena clocks stay fixed at Lichess's delayed readings. Official broadcast clocks use the round detail's post-move times and elapsed `thinkTime`, even without PGN clock annotations. Require the matching game, full FEN and last move before applying the clock, and preserve the receipt timestamp across PGN recovery. Repeated PGN annotations for the same position preserve the newer clock anchor.
- Keep the broadcast PGN stream as the routine move feed. If round details show a later ply, recover only through a PGN continuation of the history confirmed at application time. A stale round response or divergent PGN must leave the current history intact. Keep explicit history and open engine previews pinned. Open engine previews announce confirmed live moves and honor the normal move sound preference in View and Analyze, speaking every verified move in order and using the newest move for the catch-up sound cue. Escaping a preview restores the source cursor, so live following resumes when it was active and history review stays pinned. Returning from Analyze to a previously following View resumes at the current confirmed position. Home or `live` explicitly resumes following. `T` and `clock live` read current clocks, and `clock history` reads the reviewed ply.
- Before refactoring these paths, read [clock synchronization](docs/clock_synchronization.md) and [live board synchronization](docs/live_board_synchronization.md). Run `python -m pytest -q tests/unit/test_broadcast_round_session.py tests/unit/test_broadcast_freshness.py tests/unit/test_broadcast_retry.py tests/unit/test_clock_regressions.py tests/unit/test_lichess_online_session.py tests/unit/test_spectator_stream.py`. Keep test coverage of clock math, pinned cursors, and duplicate feedback when reorganizing the tests.

## Engine and fair-play boundary

- The local UCI integration uses `chess.engine` from python-chess, an external user-configured executable, worker execution, bounded engine lifecycle, cancellation, stale-result protection, and temporary boards for MultiPV exploration. Preserve these boundaries. Do not ship or silently download Stockfish by default.
- **Never make engine evaluation, candidate moves, AI coaching, tablebase evaluation or external assistance available to the user's own active competitive game against a human**, including correspondence play. Read-only analysis of someone else's public spectator game is allowed only while the user's account has no active competitive game; the account-wide guard must disable it whenever the user is playing or participating in any competitive game. Enforce capabilities at the controller/service boundary, not only by hiding UI controls; all future MCP routes obey the same policy.
- Recheck the game context at search start and on every transition that might invalidate a running search; cancel and discard disallowed results.
- Do not treat present policy stubs as evidence that future online gameplay already enforces fair play.

## Coding conventions

- Python 3.11+ for normal development; current GitHub Actions uses Python 3.13 on Windows. NVDA itself supplies its own embedded Python and wx runtime, so verify deployment compatibility rather than importing arbitrary pip packages at runtime.
- Existing source uses **tabs for Python indentation**, type hints, `from __future__ import annotations` where useful, small `dataclass(frozen=True)` value models, `Enum` modes/capabilities and specific `ValueError`/`PolicyError`/typed network errors. Follow nearby conventions.
- Follow `pyproject.toml`: Ruff line length 110, target Python 3.11; vendor chess is excluded from Ruff.
- Avoid broad `except Exception` except at NVDA event/lifecycle boundaries where logging and user-safe recovery are required. Never log credentials.
- Preserve public APIs unless intentionally changing them with tests and docs. Validate invalid input and preserve previous state on failed PGN imports.
- Do not add runtime dependencies without a plan to package and license them inside the NVDA archive. Keep attribution for vendored `python-chess`.
- Avoid mixing product branding changes with functional changes unless explicitly requested.

## Validation and delivery

From the repository root on Windows (PowerShell):

```powershell
python -m pip install pytest ruff scons markdown
python -m pytest
python -m ruff check addon/globalPlugins/accessibleLichess tests scripts
scons
python scripts/validate_addon_package.py
```

The Ruff command in `.github/workflows/build.yml` checks `addon/globalPlugins/accessibleLichess`, `tests`, and `scripts`. Check the current workflow and PR diagnostics before treating a CI failure as a code failure; the Ruff version used in CI may enable newer rules than a local install.

For a meaningful change, run targeted tests while developing, then the full suite, Ruff, SCons and packaging validation. Report exact commands, results and skipped checks. The validator expects exactly one `*.nvda-addon` in the repository root; remove extra old build artifacts before running it, without deleting user data.

Manual NVDA acceptance checklist: install the built package, restart NVDA, open/close/reopen with `NVDA+Alt+C`, navigate edges and both orientations, inspect names/speech/focus, enter normal and special moves, load valid/invalid PGN, navigate back/forward, verify shortcuts do not hijack text fields, unload/reload the add-on. For local engine analysis, configure an installed UCI executable, check MultiPV selection and next/previous line navigation on a temporary board, return to the unchanged game position, cancel analysis, and confirm the process exits on close/unload. Live authenticated gameplay is not implemented.

Update docs/keyboard commands, tests, and add-on metadata when behavior changes. In the final work report include files changed, user-visible behavior, tests/build evidence, unverified NVDA scenarios, known limitations, and the branch/PR link. Do not claim that a draft PR is merged or that the add-on is ready for rated play until the relevant tests and manual acceptance checks pass.
