# Interaction and presentation consolidation — audit status

This file tracks the 16 acceptance criteria from the consolidated ChessBeacon UI/UX and architecture audit. It is evidence-oriented: a criterion is only marked **Met** when both automated validation and the relevant live NVDA check have passed.

## Validation baseline

- `python -m pytest` — 1290 passed, 1 skipped
- `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` — clean
- `python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application` — 0 errors
- `python scripts/check_architecture.py` — passed
- `scons` and `python scripts/validate_addon_package.py` — package built and validated
- Installed add-on rebuilt and exercised under NVDA 2026.3.1 with debug logging

## Acceptance criteria

| # | Criterion | Status | Evidence and remaining work |
| - | --------- | ------ | --------------------------- |
| 1 | Every public feature has an appropriate accessible interaction surface | Met | Native controls, board shortcuts and a parser-backed command reference coexist. `test_command_reference.py` parses every documented example and checks every `CommandKind` has a help topic. |
| 2 | Native controls reflect actual application state | Partial | Stop analysis is now hidden unless cancellation is possible and was live-verified. Resign, retry, draw, save, challenge and spectator-export controls are projected from session/account state. Online challenge and active-game actions still need a live eligible account/game. |
| 3 | Command-only features remain fast and expressive | Met | Exploration, inspection, branch selection and engine-line commands remain command-driven; documented examples parse in `test_command_reference.py`. |
| 4 | Command help is accurate and context-sensitive | Met | `help`, `help <topic>`, `help all` and command-name aliases are covered by tests; `help pieces` was live-verified as Board inspection. |
| 5 | Rejected commands retain editable input | Met | `CommandField` preserves rejected text; live `line 2>1(40)` remained editable while accepted `e4` cleared once. |
| 6 | No duplicated execution logic across interaction surfaces | Met | Keyboard, commands and buttons route through `BoardWorkspaceSession.dispatch()` and the shared command executor; architecture boundaries pass. |
| 7 | Irrelevant controls are absent from keyboard navigation | Partial | Stop analysis and retry visibility are state-aware. Opening an engine line now fits and scrolls the review page, but the native line buttons still overlap the command field at the default window size. |
| 8 | Engine configuration is consistently resolved | Partial | One `EngineSettingsSnapshot` path feeds analysis; earlier engine-audit concerns have not been fully revalidated in this pass. |
| 9 | Engine and history controls reflect actual navigation state | Met | History controls derive from `HistoryState` and disable with no navigator. Engine-line projection is correct, "Previous engine move" is hidden at ply 0 and appears after stepping, and both were live-verified. Native-button viewport placement is tracked under criterion 7. |
| 10 | Settings do not expose irrelevant chessboard controls | Met | Settings activity is keyboard-isolated from board shortcuts; live settings isolation and focus restoration passed. |
| 11 | Shared components replace duplicated workspace behavior | Met | Shared projections and adapters cover history, engine lines, analysis controls, clocks, focus, control visibility, command input and result presentation; architecture checker passes. |
| 12 | NVDA announcements use consistent, natural chess language | Met | Shared move/engine/position presenters are used; duplicate engine-line summary feedback was removed and live-verified as a single announcement. |
| 13 | Dynamic UI changes preserve logical focus | Met | Control visibility moves focus to a meaningful fallback; stale background callbacks are discarded. Stop-analysis hiding was live-verified. |
| 14 | Stale operations cannot overwrite current UI state | Met | `OperationCoordinator` and revision checks gate analysis, save and engine results; regression tests cover stale results. |
| 15 | Fair-play authorization is preserved | Met | Capability checks remain enforced at controller/service boundaries; architecture and policy tests pass. No live competitive game was used. |
| 16 | Automated tests and live NVDA acceptance checks pass | Partial | Automated validation is clean. Offline review, analysis, engine lines, command input, help, settings isolation and stop-analysis states were live-tested. Live online gameplay/challenge actions and full engine-line native-button scrolling remain unverified. |

## Remaining live gaps

1. Online challenge accept/decline/cancel and active-game resign/draw actions need an eligible signed-in account and game.
2. Engine-line native buttons are fitted and scrolled into the review viewport (top 805), but still overlap the command field at the default window size; keyboard shortcuts work and manual scrolling remains possible. "Previous engine move" is now hidden at ply 0 and appears after stepping.
3. The full engine-configuration authority review from the earlier engine audit has not been revalidated in this pass.

No criterion is claimed complete without the evidence listed above.
