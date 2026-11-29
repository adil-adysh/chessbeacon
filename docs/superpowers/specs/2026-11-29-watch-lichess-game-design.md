# Watch Lichess Game Design

> **Superseded entry flow:** The original design accepted a game ID from Play Online. Current Watch Live discovers active Arena tournaments and games instead; the spectator viewer behavior below remains in use.

## Intent

Add a keyboard-first, strictly read-only Lichess spectator workflow to ChessBeacon. Users can follow the public spectator feed, review the server-provided game history, analyze a reconstructible viewed position with the existing UCI engine, explore temporary PV positions, and save available PGN.

## Goals and limits

- Preserve existing offline and authenticated-play behavior.
- Keep authoritative live position, viewed history position, and analysis PV position separate.
- Never submit moves or Board API actions from spectator mode.
- Honor the account-wide competitive-game guard for engine access.
- Use only public official Lichess APIs; ongoing spectator updates are delayed by three plies.
- If export or history is unavailable, show the initial/current FEN as available and do not infer missing moves.
- Manual NVDA speech, focus, live-network, and real Stockfish checks remain separate from automated tests.

## Approaches

1. Reuse `OnlineGameSession` and the Board API stream. Rejected because it is a participant API and its session can submit moves.
2. Add isolated public spectator client/session/cursor/stream modules and an accessible wx workspace that reuses the existing engine service. Chosen because it preserves read-only network ownership and makes history and PV isolation testable without replacing current online-play state.
3. Put spectating into the main controller as another online-game mode. Rejected because it couples spectator navigation and worker updates to move submission and the current main-menu refactor.

## Architecture and behavior

- `lichess/spectator.py` parses IDs/URLs and validates public stream and export metadata.
- `lichess/spectator_stream.py` owns a bounded event queue, background NDJSON stream, reconnect/backoff, deduplication, rate-limit wait, and cancellation.
- `sessions/spectator.py` owns immutable authoritative snapshots and a distinct `SpectatorCursor`; history comes only from a validated PGN/export or confirmed contiguous UCI updates.
- A dedicated Watch Game wx workspace adapts the current dialog's 64 accessible square buttons and command/keyboard handlers; starting analysis uses a position source backed by the cursor and the parent dialog's account guard.
- Live updates refresh the session but only refresh the viewed board when following live. Analysis results are tagged with a position ID and stale results are dropped. PV navigation is temporary and read-only.
- Route Watch Game through the main-menu Watch Live tournament browser; do not expose direct game-ID entry on Play Online.

## Constraints and decisions left to implementation

Use existing `LichessClient`, `EngineService`, `EngineAnalysisController`, `VariationNavigator`, `ChessController`, PGN parser, keyboard mapper, and speech helpers where their interfaces fit. All I/O remains off the wx thread. Closing the viewer cancels only its stream/search, never the Lichess game. Keep status, clock and player fields optional when the public API omits them.
