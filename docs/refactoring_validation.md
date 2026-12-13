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

### Important limitation

The installed add-on was built at 17:20:59 and contains `workspace_lifecycle.py`
but not the later `activity_registry`, `displayed_position`, `escape_behavior`,
`capability_probe` or engine-control extraction modules. It therefore validates
the Milestone 1–2 build in the real NVDA runtime, **not HEAD**. Validating HEAD
under NVDA requires installing the new artifact and restarting NVDA; that was not
done because it would interrupt the active screen-reader session in use during
this pass. The packaged HEAD artifact was instead import-checked as above.

## Still unverified

- HEAD installed in NVDA and exercised after a restart.
- Live Arena spectator and official-broadcast loading before the first position
  against real Lichess streams.
- Authenticated online gameplay, fair-play gating and account activity changes.
- Engine analysis started from the UI (the service-level real engine path passed).
- Add-on unload/reload and NVDA shutdown with the HEAD build.
- Rapid activity transitions with real network work in flight.

These require an installed HEAD build and live Lichess account/network; none can
be proven by the unit suite or package import check.
