# Official Broadcast Round Browser Design

## Intent

Add a separate **Official broadcasts** activity so NVDA users can discover Lichess official broadcasts, find events such as the World Chess Championship, choose a round and game, and follow its live PGN updates with keyboard navigation and speech. Keep this flow distinct from the existing Arena **Watch Live** browser.

## Goals

- Browse the public official broadcast index without requiring an account; preserve tournament and round names, dates and links.
- Search recent official broadcasts using Lichess's authenticated search endpoint, with local filtering of the public index available while disconnected.
- Select a tournament, round and game; display a read-only board, accessible game list and current broadcast status.
- Follow the documented round PGN stream, apply whole-game updates on a worker, de-duplicate updates, and keep move-history navigation separate from the latest broadcast position.
- Reuse ChessBeacon's existing OAuth/credential store and request the documented `study:read` scope for search and PGN streaming.
- Cancel and close the stream when the round browser closes; keep all network and PGN parsing work off the NVDA UI thread.
- Preserve Arena Watch Live, offline chess, account fair-play protections, and the established modal `ShowModal`/`EndModal`/`Destroy` ownership pattern.

## Non-goals

- Creating or editing broadcasts, posting moves, joining games, or writing to Lichess.
- Replacing Arena tournament browsing or merging Arena and broadcast data into one list.
- Scraping Lichess web pages, inferring moves absent from PGN, or adding engine assistance during an account's active competitive game.
- Guaranteeing a particular championship is currently live or listed by Lichess.

## Approaches considered

1. **Scrape Lichess broadcast pages.** Rejected because it is brittle and the official API provides the needed discovery and stream operations.
2. **Use the public index and official search, then stream each selected round as PGN.** Chosen because it follows Lichess's documented read APIs, supports public discovery and remote search, and cleanly separates official broadcasts from Arena games.
3. **Ask users to paste broadcast URLs or PGN links.** Rejected because it does not provide the accessible event/round discovery requested.

## API and account behavior

- Public discovery: `GET /api/broadcast?nb=100`, `Accept: application/x-ndjson`, no token. Parse each official tournament with its embedded rounds.
- Remote search: `GET /api/broadcast/search?q=...&page=...`, JSON, OAuth `study:read`. Show an actionable sign-in message when no suitable token is available. Local filtering remains available over the loaded public index.
- Live round: `GET /api/stream/broadcast/round/{roundId}.pgn`, `Accept: application/x-chess-pgn`, OAuth `study:read`. The stream first yields every game, then full PGN updates for changed/added games. Never substitute Arena's game stream.
- Include `study:read` in the existing PKCE authorization scope set. Existing tokens without it trigger the existing authorization flow; credentials stay in Windows Credential Manager.
- Respect serialized request opening, explicit cancellation, rate-limit errors and `Retry-After`; do not retry in a tight loop.

## UI and lifecycle

Add an **Official broadcasts** main-menu entry. The browser provides a search field, refresh/search controls, an official tournament list, its round list, and a selected round's game list. Opening a game presents a read-only chess board and the existing move-history controls. Escape and explicit Close/Back end modal loops with `EndModal`; the owner destroys dialogs in `finally`. The round stream is closed when its owner closes, and updates never move focus.

Accessible names include tournament, round, player names and board/game identity where supplied. Loading, empty, unavailable authorization, rate-limit, parse and connection states are announced concisely. A live update changes the selected game's labels and position but does not interrupt the current focus or unsolicitedly speak every move.

## Data boundaries

- New pure-Python broadcast API, PGN framing/parser and cancellable round stream service live under `accessible_lichess/lichess/`.
- The controller/session layer owns immutable broadcast game snapshots and a monotonic revision. PGN history remains structured and independent of speech strings.
- wx dialogs in `nvda_integration.py` only collect user actions and apply queued snapshots on the UI thread.
- No online move submission is exposed. Account-wide capability guards remain authoritative for any later analysis actions.

## Acceptance

- Mocked tests cover official NDJSON, authenticated search, malformed/duplicate broadcasts and rounds, framing of multi-game PGN update streams, cancellation/response closure, stale revisions and history cursor behavior.
- Full pytest, Ruff, SCons and archive validation pass.
- Live NVDA validation installs the artifact, opens the new menu entry, searches for a known official event when available, traverses rounds and games, follows a game stream if one is active, and verifies focus/speech and modal close/destroy behavior. If no championship or live round is listed, record that data limitation while verifying public discovery and a suitable available broadcast.
