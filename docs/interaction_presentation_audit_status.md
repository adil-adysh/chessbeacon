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
| 2 | Native controls reflect actual application state | Partial | Analysis uses one stateful Analyze/Stop/Stopping button whose action is resolved from active work and current mode; offline game lifecycle uses one stateful action. Signed-out Play Online shows Connect account and no Resign, draw, or Send challenge controls; challenge creation is projected only when an account is connected. Resign, retry, draw, save and spectator-export controls are projected from session/account state. Online challenge accept/decline/cancel and active-game actions still need a live eligible account/game. |
| 3 | Command-only features remain fast and expressive | Met | Exploration, inspection, branch selection and engine-line commands remain command-driven; documented examples parse in `test_command_reference.py`. |
| 4 | Command help is accurate and context-sensitive | Met | `help`, `help <topic>`, `help all` and command-name aliases are covered by tests; `help pieces` was live-verified as Board inspection. |
| 5 | Rejected commands retain editable input | Met | `CommandField` preserves rejected text; live `line 2>1(40)` remained editable while accepted `e4` cleared once. |
| 6 | No duplicated execution logic across interaction surfaces | Met | Keyboard, commands and buttons route through `BoardWorkspaceSession.dispatch()` and the shared command executor; architecture boundaries pass. |
| 7 | Irrelevant controls are absent from keyboard navigation | Met | The stateful analysis control disables while cancellation is completing, and unavailable analysis is gated by source policy. Engine-line navigation now sits above the candidate list; Previous is hidden at ply 0; the native Next button receives focus at top 726 and activates correctly. |
| 8 | Engine configuration is consistently resolved | Met | `EngineSettingsStore.current()` returns a fresh immutable snapshot on every read, `test_engine_settings.py` covers analysis, exploration and opponent resolution, and a new test proves external configuration changes are observed rather than retained from a stale snapshot. The review panel reads its controls into that same snapshot before starting analysis. |
| 9 | Engine and history controls reflect actual navigation state | Met | History controls derive from `HistoryState` and disable with no navigator. Engine-line projection is correct, "Previous engine move" is hidden at ply 0 and appears after stepping, and both were live-verified. Native-button viewport placement is tracked under criterion 7. |
| 10 | Settings do not expose irrelevant chessboard controls | Met | Settings activity is keyboard-isolated from board shortcuts; live settings isolation and focus restoration passed. |
| 11 | Shared components replace duplicated workspace behavior | Met | Shared projections and adapters cover history, engine lines, analysis controls, clocks, focus, control visibility, command input and result presentation; architecture checker passes. |
| 12 | NVDA announcements use consistent, natural chess language | Met | Shared move/engine/position presenters are used; duplicate engine-line summary feedback was removed and live-verified as a single announcement. |
| 13 | Dynamic UI changes preserve logical focus | Met | Control visibility moves focus to a meaningful fallback; stale background callbacks are discarded. Stop-analysis hiding was live-verified. |
| 14 | Stale operations cannot overwrite current UI state | Met | `OperationCoordinator` and revision checks gate analysis, save and engine results; regression tests cover stale results. |
| 15 | Fair-play authorization is preserved | Met | Capability checks remain enforced at controller/service boundaries; architecture and policy tests pass. No live competitive game was used. |
| 16 | Automated tests and live NVDA acceptance checks pass | Partial | Automated validation is clean. Offline review, analysis, engine lines, command input, help, settings isolation and stop-analysis states were live-tested. Live online gameplay/challenge actions and full engine-line native-button scrolling remain unverified. |

## Remaining live gaps

1. Online challenge accept/decline/cancel, active-game draw/resign and the fair-play guard during a live game need an eligible signed-in account and game. Follow [online_live_acceptance.md](online_live_acceptance.md) and record observed evidence before closing criteria 2 and 16.

No criterion is claimed complete without the evidence listed above.

## Follow-up activity UX audit (2026-12-12)

The follow-up reviewed Main Menu, Offline, Continue a game, Play Online, My Games, Watch Live, Watch Game, Official broadcasts, Review & Analyze, Chess engines, Settings, and Lichess account. A later engine-control code audit aligned branch/position start routing and aggregate stop behavior across Review & Analyze and Watch Game, and added matching status/settings readback controls to Watch Game.

- Offline game lifecycle and engine analysis each use one stateful action whose label and enabled state come from the live session/search state. Retry, undo, resign, draw claim, save, and completed-game analysis remain separate because they are different operations with different eligibility.
- Review & Analyze owns saved offline-game review; Continue a game owns unfinished-game resume. Engine installation and shared analysis preferences have one editor in Chess engines. Settings and analysis workspaces link to that editor rather than copying its controls.
- Play Online no longer repeats the main-menu account-management shortcut. My Games retains its contextual account route because its refresh and older-game actions require authentication. Broadcast sign-in remains contextual so protected searches and round actions can resume in place.
- Watch Live loads games automatically on tournament selection. Its separate Refresh games action is only for retry/on-demand refresh, shows a loading label, and disables while its request is active. Completion and error events clear the same request state.
- List activation and explicit buttons remain available together where they provide native keyboard/screen-reader access; filters, paging, remote loading, and detail views remain separate when they act on different data or scopes.

Automated regression coverage added for tournament request completion and refresh state. This follow-up is code-reviewed and unit-tested; it has not been manually revalidated under NVDA, so it does not close the live accessibility criteria above.
