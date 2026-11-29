# Watch Live Tournament Implementation Plan

## Goal

Connect the main-menu Watch Live activity to accessible discovery of live Arena tournaments and their in-progress games, then reuse the read-only spectator viewer.

## Tasks

1. **Integrate existing spectator feature with the menu refactor.** Resolve the `nvda_integration.py` import and lifecycle integration so both the persistent menu/workspace and spectator modules remain available. Run the existing spectator and navigation tests.
2. **Tournament API models and client.** Add failing parser/client tests for current started tournaments, game metadata, endpoint paths/headers, invalid payloads, and filtering of non-started games. Implement an injectable client using the existing Lichess transport.
3. **Tournament game discovery worker.** Add failing tests for worker-thread enumeration, progress delivery, cancellation/response close, bounded queues, and API errors. Implement a cancellable stream service that publishes only started game summaries.
4. **Watch Live UI integration.** Add accessible tournament/game lists, refresh actions, focus-preserving updates, and selection into the existing spectator viewer. Keep direct game-id entry off the normal board controls. Update the main menu label/help and docs. Preserve spectator analysis and enforce the account-wide fair-play policy.
5. **Final verification and delivery.** Run full pytest, Ruff, compileall, SCons, add-on archive validation, diff checks, and live NVDA acceptance. Commit the integration and feature on the task branch, then merge that verified commit into local `main` as requested.

## Key interfaces

- New `lichess/tournament_watch.py`: immutable tournament and game summaries, strict JSON/NDJSON parsing, and an injectable public tournament client.
- New/extended worker service: consumes the tournament game stream away from wx, sends bounded progress/results, and closes its response when cancelled.
- New accessible browser surface in `nvda_integration.py`: displays active tournaments, currently started games, progress/errors, and opens `WatchGameDialog` for one selected game.
- Existing `SpectatorStreamService`, `SpectatorSession`, and `SpectatorCursor` remain the owners of the selected game's read-only live state.

## Review focus

- Filter out completed, aborted, and malformed games; never pass a bad ID into a URL path.
- Keep all tournament HTTP/NDJSON processing off NVDA's UI thread and close a blocked response on cancel.
- Ensure the main-menu Watch Live entry opens tournament discovery, while the ordinary board still contains only one Main menu return action.
- Preserve account-wide engine restrictions: spectator analysis is disabled only when the user's own account has an active competitive game.
- Keep tournament list/game list focus stable as background results arrive.
