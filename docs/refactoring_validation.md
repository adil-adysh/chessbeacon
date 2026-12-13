# Architecture refactoring validation (2026-12-13)

Scope: the behavior-driven refactoring on branch `refactor/workspace-lifecycle-p0`,
from `57f0d2f` through `5891230` plus this validation pass.

## Automated evidence

| Check | Command | Result |
| --- | --- | --- |
| Full regression suite | `python -m pytest -q` | 2505 passed, 7 skipped |
| Lint | `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` | All checks passed |
| Architecture boundaries | `python scripts/check_architecture.py --base-ref 57f0d2f` | Passed |
| Packaging | `scons` then `python scripts/validate_addon_package.py` | Built and validated `accessibleLichess-0.1.0.nvda-addon` |
| Packaged imports (Python 3.13.17) | extract the artifact and import every new module | All imported; `WorkspaceLifecycle` reached `ACTIVE` |

The packaged import check covered `activity_registry`, `workspace_lifecycle`,
`workspace`, `board_workspace`, `displayed_position`, `escape_behavior`,
`capability_probe`, `engine_analysis_controls` and `speech` from the built archive.

## Real engine evidence

Using the user-installed Stockfish 19 executable and the real `EngineService`
(not a mock), with `multipv=2` and a 1.5 s limit on the start position:

```text
STATUS AnalysisStatus.COMPLETE
VARIATIONS 2
LINE 1 27 e4 e5
LINE 2 22 d4 Nf6 c4 e6 Nc3
```

The service configured the engine, returned parsed candidate lines and shut the
process down cleanly.

## Live NVDA session observation

NVDA 2026.3.1 was running with the `accessibleLichess` add-on loaded and an
offline ChessBeacon board focused. Through the NVDA bridge:

- The main menu opened from the dialog's **Main menu** button and from the
  `NVDA+Alt+C` global gesture.
- **Review a game or analyze a position** opened a separate
  `ChessBeacon — Review & Analyze` dialog with focus on `E2, white pawn` and the
  expected starting position.
- Returning through **Continue a game** restored the original offline dialog with
  the unchanged summary `Black to move. Last move: White bishop from c1 to f4.`
- **Settings** opened in the offline workspace with focus on **Speech verbosity**;
  Escape returned to the main menu as designed.
- The original focus was restored to `D6, black pawn` afterwards.
- `health_snapshot` reported `error_count: 0`; no visible add-on error occurred.

### Live Arena spectator

From the main menu, **Watch an Arena game** discovered real tournaments and
loaded 59 in-progress games from the `≤2000 SuperBlitz Arena`. Selecting
`dev_5005 versus BeginnerChess1200` and activating **Watch selected game** opened
`Watch Lichess Game` with:

- `Spectator connection: connected and synchronized`
- `10. White queen from d3 to e2.`
- `Validated stream move history is available through the latest confirmed position.`

Escape closed the viewer and then Watch Live. This exercises the real Lichess
spectator stream and source binding, not a mock.

An official-broadcast game viewer was also available in the running session
(`Watch Official Broadcast Game`, broadcast `Taxz9qK9`): it showed the completed
round connection, `Validated live broadcast PGN history is available through the
latest update.` and an open temporary engine variation. The viewer was left
untouched; this confirms the real broadcast history and preview surface render,
not the broadcast-browser discovery flow.

One recovery gap surfaced in the installed build: after Watch Live closed, using
the menu's **Return to previous activity** could leave the add-on with no visible
window (the menu was hidden and the transient activity had no workspace page).
Pressing `NVDA+Alt+C` recovered and **Continue a game** restored the offline board
with the unchanged position and focus on `D6, black pawn`. HEAD now makes the
coordinator recover to the menu when a restored activity has no workspace page,
with a regression test in `test_ui_navigation.py`.

### Important limitation

The installed add-on was built at 17:20:59 and contains `workspace_lifecycle.py`
but not the later `activity_registry`, `displayed_position`, `escape_behavior`,
`capability_probe` or engine-control extraction modules. It therefore validates
the Milestone 1–2 build in the real NVDA runtime, **not HEAD**. Validating HEAD
under NVDA requires installing the new artifact and restarting NVDA; that was not
done because it would interrupt the active screen-reader session in use during
this pass. The packaged HEAD artifact was instead import-checked as above.

## Still unverified

- HEAD installed in NVDA and exercised after a restart (including the navigation
  fallback above and the registry-driven workspace selection).
- Official-broadcast discovery and a before-first-position round load were not
  exercised; a completed-round broadcast viewer with validated history was
  observed in the live session.
- Authenticated online gameplay, fair-play gating and account activity changes.
- Engine analysis started from the UI (the service-level real engine path passed;
  a spectator `V` request produced no visible result within the observation
  window, so it is not claimed as verified).
- Add-on unload/reload and NVDA shutdown with the HEAD build.
- Rapid activity transitions with real network work in flight.

These require an installed HEAD build and, for the remaining live paths, a live
Lichess account/network; none can be proven by the unit suite or package import
check.
