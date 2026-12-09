# Server-Synchronized Clock Implementation Plan

## Goal

Make clock readings advance locally between Lichess events for supported online, spectator, Arena, and official broadcast views, while retaining server authority and keeping offline clocks independent. Every reading must expose what is known about its source, age, running state, and estimate quality.

## Evidence and constraints

- `OnlineClock` already extrapolates one side from a monotonic baseline, but stores no lifecycle or freshness state, samples each color separately, and is not reused by spectator or broadcast sessions.
- Public move streams return `wc` and `bc` in seconds. Lila's `ApiMoveStream.scala` constructs historical entries from clock history and, for live events, pairs a delayed position with the current `game.clock.remainingTime`. The API delays eligible games by three plies. Therefore public stream clock and delayed board turn may refer to different game moments; do not claim exact synchronization or infer the live active color from a delayed FEN.
- Board API clock fields are milliseconds. Broadcast detail `players[*].clock` is centiseconds, and PGN `%clk` is a per-move remaining-time annotation. The broadcast stream yields PGN updates, not a continuously sampled clock. Round-level live state and an unfinished PGN result do not prove that a particular clock is running.
- Local countdowns are display estimates. Only a server terminal state can finish an online game. Clock updates remain separate from board-position updates and cannot cancel or reset analysis.
- The repository's configured baseline is 1,433 passed and 3 skipped on Python 3.13.17.

## Design

1. Add framework-independent immutable measurement, reading, source, freshness, running, and lifecycle models in `application/clock_models.py`.
2. Add one lock-protected `SynchronizedClock` with an injected monotonic source. It captures both colors in one atomic reading, rebases only on a new measurement identity, rejects older revisions, clamps only displayed estimates at zero, and exposes stale/reconnecting/paused/completed/closed states. Preserve `OnlineClock` compatibility as an adapter during migration.
3. Feed measurements from online game events, public spectator events, broadcast PGN annotations, and round details at the event-receipt boundary. Carry source-specific precision and provenance. Do not turn retained clock fields into new measurements.
4. For authenticated Board API games, use the validated board turn and server `started`/terminal status. For public spectator streams, identify the three-ply delay and use only a source-supported running side; when that cannot be known, report a last measurement rather than inventing a countdown. For broadcasts, only estimate after a newly observed move when its clock annotation and turn are known; mark the baseline stale when timing metadata does not justify a running estimate.
5. Add a clock-only presentation path to the existing UI timers. Refresh labels on changed text only, keep clock queries on the same reading, and never redraw squares, move focus, or speak on each tick. Preserve independent live and historical readings.
6. Reuse the existing warning tracker and sound preferences. Warn once per threshold crossing, reset/rearm on authoritative correction or added time, and never play a game-result sound from an estimated zero.
7. Add fake-monotonic unit and integration regressions for clock arithmetic, identity, lifecycle, event parsing, presentation isolation, offline behavior, warnings, and resource cleanup. Add architecture checks and an opt-in read-only Lichess probe with sanitized fixtures.
8. Update architecture/API/accessibility/keyboard/changelog docs, run the full deterministic suite, Ruff, architecture checks, type checks configured by the repository, SCons and package validation, then install/restart NVDA and record the accessible live-view scenarios that can be safely observed. Do not create or modify a real game.

## Implementation sequence

1. Add the models and shared clock with focused tests first.
2. Migrate authenticated online clocks and lifecycle transitions.
3. Add spectator measurement provenance and conservative delay-aware estimates.
4. Add per-game broadcast measurement provenance and conservative PGN estimates.
5. Separate live/historical clock presentation; preserve analysis, cursor, and focus.
6. Extend warning/sound settings and architecture checks.
7. Add empirical probe and fixtures; document known API limitations.
8. Run all required validation and installed NVDA scenarios; report any scenario that cannot be verified.

## Verification record

- Baseline: `python -m pytest` — 1,433 passed, 3 skipped.
- Runtime baseline: NVDA 2026.3.1 is running and the bridge reports a `Watch Official Broadcast Game` dialog in its scope. The currently foreground window is ChatGPT; a fresh UI observation is required before interacting with the chess dialog.
- API source inspected: Lichess `modules/round/src/main/ApiMoveStream.scala` on `master`; it shows three-move delay and emits `wc`/`bc` as rounded seconds while delayed position construction can differ from the live clock source.
- Shared remote clock contracts, atomic monotonic countdown, online lifecycle handling, public spectator provenance and per-game broadcast estimates are implemented on `fix/server-synchronized-game-clocks`.
- PGN `%clk` and `%emt` history is retained per ply; `T` reports a historical entry and `clock live` explicitly reads the current source.
- Read-only empirical probe on 2026-12-08 sampled broadcast `vRbnvNEi` twice 10.21 seconds apart: raw player clocks remained `531200` / `580600`, while raw `thinkTime` changed `63` to `73`; no unit or meaning is inferred.
- Public spectator timing remains a non-ticking estimate because the delayed FEN and clock values can refer to different game moments and the response has no active-color field.
- Focused tests after UI and historical clock integration: `python -m pytest tests/unit/test_commands.py tests/unit/test_spectator_session.py tests/unit/test_lichess_broadcasts.py tests/unit/test_synchronized_clock.py tests/unit/test_game_clock.py -q` — 192 passed before the final replay regression was added.
- Remaining: run full test suite, Ruff, architecture/type checks, SCons and archive validation; install/restart NVDA and perform the recorded safe, read-only acceptance cases.
