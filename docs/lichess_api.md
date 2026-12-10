# Lichess API foundation

M0 implements public unauthenticated `GET https://lichess.org/api/user/{username}` and parses `id`, `username` and optional `title`. All finite HTTP requests and stream opens share the centralized `LichessApiGateway` (`lichess/gateway.py`) for priority scheduling (`RequestPriority`), single-flight `GET` deduplication, descriptive `User-Agent`, timeout enforcement, and unified HTTP 429 cooldown across public and authenticated clients. Incremental user completed-game metadata uses `GET /api/games/user/{username}` (`Accept: application/x-ndjson`, `pgnInJson=false`, `opening=true`, `since` / `until`, bounded overlap) into account-partitioned `redb` storage (`PersistentLichessStore`), while full game PGN exports (`/game/export/{gameId}.pgn`) are fetched on demand and cached persistently. See [Lichess Platform Report](lichess_platform_report.md) for the complete endpoint, scope, cache, and retry inventory.

The client also includes a cancellable NDJSON iterator with bounded reconnect attempts. The official broadcasts index returns NDJSON, with one broadcast object per line, and is public. The browser locally filters that index. Remote event search uses `/api/broadcast/search?q=...&page=...`; its results include page metadata and are grouped by tournament as previews. `/api/broadcast/{tournamentId}` loads full tournament details, while `/api/broadcast/-/-/{roundId}` returns round summaries and player metadata. These authenticated reads require OAuth `study:read`, as do round PGN export at `/api/broadcast/round/{roundId}.pgn` and streaming at [`/api/stream/broadcast/round/{roundId}.pgn`](https://github.com/lichess-org/api/blob/master/doc/specs/tags/broadcasts/api-stream-broadcast-round-broadcastRoundId-pgn.yaml). PGN endpoints return `application/x-chess-pgn` chunks, not NDJSON. The browser validates standard-chess moves with bundled python-chess and presents games read-only. Completed rounds load a PGN snapshot without a persistent stream. A bounded event queue drops no silent excess updates: overflow ends that round with an explicit error. Stream cancellation closes the response. Lichess may update whole-game PGNs, so live positions can lag the playing site; the UI reports only the latest received PGN position.

Remote broadcast search, event and round detail reads, PGN export and the round stream use the existing OAuth Authorization Code with PKCE flow. The requested scopes include `study:read`; the existing scope validation detects old tokens and reopens authorization when needed. Tokens remain in Windows Credential Manager. Network operations and PGN parsing belong on worker threads, not NVDA's main thread. Official broadcasts are a separate Lichess feature from Arena tournaments, which continue to use Watch Live's public spectator endpoints.

The loopback callback accepts only a request whose `state` matches the pending authorization, answering 403 for anything else, and every accepted connection is bounded by the authorization deadline. RFC 6749 requires the `state` value in error responses, so a denied authorization still ends the attempt with its message instead of waiting for the deadline. Cancellation is checked after the callback, after the token exchange and immediately before the token is stored, so a cancelled sign-in never commits a credential.

## Stream failure and rate-limit policy

All four Lichess streams share the policy in `accessible_lichess.lichess.streaming`:

| Response | Class | Action |
| --- | --- | --- |
| 401 | `authentication` | Stop and tell the user to sign in again |
| 403 | `permission` | Stop and report missing access |
| 404 | `not_found` | Stop and report the resource is gone |
| 408, 425, 5xx | `transient` | Retry with bounded backoff |
| 429 | `rate_limit` | Retry after a finite cooldown derived from `Retry-After` (default 60s, minimum per stream, capped at 300s) |
| other 4xx | `protocol` | Stop |
| malformed payload | `protocol` | Stop |
| timeout/OSError | `transient` | Retry |

A missing, malformed, negative, NaN or infinite `Retry-After` is treated as the 60-second default. The authenticated client stores only finite cooldown deadlines, so a hostile header cannot make every later request raise `OverflowError`.

The failure budget is consecutive: it resets after a connection stays healthy for 30 seconds, so transient infrastructure failures spread across a long session do not exhaust automatic recovery.

The UI treats each validated stream or broadcast snapshot as authoritative input. Revision-only clock/player updates refresh metadata without creating a position event or move sound. Full confirmed move history is required to reconcile multiple missed plies; the UI does not fabricate moves from a final FEN. Public and broadcast watchers preserve their independent displayed review cursor while their live source advances. See [live board synchronization](live_board_synchronization.md).

See [Lichess streaming behavior](lichess_streaming_behavior.md) for empirical wire-protocol findings, clock unit conventions (`wc`/`bc` seconds on `/api/stream/game/{id}`, centiseconds on `/api/broadcast/-/-/{roundId}`, milliseconds on Board API `gameFull`/`gameState`), exponential stream backoff, and the 300-second broadcast stream read timeout.

The 2026-12-08 live-round check is recorded in [live board synchronization](live_board_synchronization.md): the round stream returned complete game PGNs with usable IDs and both `%clk` values. Its first UI attempt showed a missing-game-ID stream error that did not reproduce in a subsequent seven-game capture; the failing payload was not retained. A later incremental move and its UI clock/speech update were not observed, so those remain installed-NVDA acceptance items.

## Clock units and clock freshness

Clock sources are normalized into integer milliseconds by their transport/session boundary: Board API `wtime`/`btime` already use milliseconds, public spectator `wc`/`bc` are rounded seconds, broadcast round `players[*].clock` values are centiseconds, and PGN `%clk` / `%emt` annotations are parsed as durations. Do not compare or format these raw values without their source-specific conversion. Local countdowns use monotonic receipt time, do not apply increments independently, and never determine the official game result. Public spectator FEN is delayed by three plies on eligible games, while its clock JSON omits an active-color field; ChessBeacon reports those readings as estimated and does not infer live turn from the delayed board. See [clock synchronization](clock_synchronization.md) and [streaming behavior](lichess_streaming_behavior.md#clock-measurement-freshness-and-running-side).
