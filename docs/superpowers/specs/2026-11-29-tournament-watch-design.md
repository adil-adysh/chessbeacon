# Watch Live Tournament Design

## Intent

Make the existing Watch Live menu entry discover live Lichess Arena tournaments, list the games currently in progress in a selected tournament, and open a selected game in the existing public, read-only spectator view. This keeps tournament discovery separate from the normal board and Play Online account controls.

## Goals and limits

- List tournaments reported as started by Lichess, then filter a selected tournament's games to those with status `started`.
- Keep HTTP and stream parsing on workers; present results and move focus only on the NVDA UI thread.
- Reuse the existing spectator stream, board view, history cursor, and shutdown behavior.
- Keep live spectating read-only; allow engine analysis of public games only while the user's own account has no active competitive game.
- Preserve the main-menu architecture: Watch Live is launched from the main menu, and the ordinary board has one Main menu return action without a duplicate activity list.
- Use only official Lichess APIs, with cancellable responses, bounded waits, and the existing injectable transport.

Non-goals: broadcast round discovery, joining tournaments, and move submission. Engine analysis is available on a watched public game when the account-wide fair-play guard allows it.

## Approaches considered

1. Ask users to paste a game ID. This is already available on the feature branch, but doesn't satisfy tournament-wide discovery.
2. Add a tournament browser backed by Lichess's current Arena tournament list and per-tournament game stream, then reuse the spectator viewer. Chosen because it directly lists active tournament games, has public documented endpoints, and preserves the separate read-only spectator boundary.
3. Parse Lichess web pages or use broadcast PGN APIs. Rejected because web scraping is unnecessary, and broadcast rounds represent relayed events rather than Arena tournament pairings.

## Interaction

Watch Live opens an accessible browser with Refresh tournaments, an active tournament list, and a game list. Selecting a tournament loads its games in the background and shows only currently started games, with opponent names and the game ID as a fallback label. Refresh games rescans the selected event. Opening a game starts the existing read-only spectator viewer. Escape or Back returns to the tournament browser; closing that browser returns to the main menu. Incoming updates never steal focus.

The ordinary board remains the persistent gameplay workspace and retains only its single Main menu return action. No tournament browser or activity list is added to the board's controls.

## Data and safety

- `GET /api/tournament` supplies current Arena tournaments; use only its `started` list.
- `GET /api/tournament/{id}/games` supplies tournament games as NDJSON. Request tags and omit moves, filter for `status == "started"`, and keep every result in the selected tournament.
- The read-only spectator board opens standard chess games, including `fromPosition` games that use a standard chess starting FEN; other Lichess variants remain visible in the tournament list but cannot be opened in this standard-board viewer.
- Apply stream updates and accessible control changes through `wx.CallAfter`/the UI timer. Cancellation closes the stream and workers have bounded shutdown.
- Live game boards remain read-only and never offer move submission. Engine analysis uses the account-wide capability guard: analysis is blocked only while the user's own account has an active competitive game. No credentials are required for public tournament discovery.
- The existing individual game spectator feed is delayed by three plies; label the position “latest available” rather than claiming it is the game's actual current position.

## Delivery and verification

Merge the existing Watch Live implementation into the current main-menu branch, resolve integration conflicts without losing main-menu or account behavior, then add tournament discovery with test-first parsing/client coverage. Verify the real list and game stream with the installed NVDA add-on where an active Arena tournament is available. Run pytest, Ruff, SCons, and package validation. A tournament without started games, blocked network, unavailable NVDA bridge, or absent UCI engine limits only the corresponding manual check and must be recorded explicitly.
