# Lichess API and Live-Streaming Behavior — Empirical Research Report

**Observation date:** 2026-12-08  
**Environment:** Live probes executed from Windows/Python 3.13 against `https://lichess.org` via `scripts/lichess_probes/` (`discover_live_games.py`, `probe_game_stream.py`, `probe_broadcast_stream.py`, `probe_reconnection.py`, `compare_stream_and_export.py`).  
**Safety boundary:** Read-only endpoints only; no challenges, moves, resignations, or broadcast mutations were issued. All credentials and personal flairs were stripped from recorded fixtures.

## Evidence Classification Legend

1. **Directly observed**: Captured on the wire during live 2026-12-08 probes.
2. **Documented by Lichess**: Confirmed in Lichess API reference / `lichess-org/api` OpenAPI specs.
3. **Inferred**: Reasoned from observed responses, HTTP headers, or cross-endpoint comparisons; not directly triggered as an isolated server event.
4. **Unverified**: Not observable in read-only probes (e.g., live authenticated `/api/board/game/stream/{id}` play, HTTP 429 rate-limit bursts); covered by deterministic synthetic tests.

---

## 1. Public Game Spectator Stream (`GET /api/stream/game/{id}`)

**Classification:** Directly observed (`24WZaDdO` bullet, `Z13z2r0c` classical, `fwBg35sk` rapid, `sdK9uATp` bullet-to-resign, `D79x06l0` finished Arena mate) + Documented by Lichess.

### 1.1 Initial connection, payload ordering, and missing fields

- **Headers:** `HTTP 200 OK`, `Content-Type: application/x-ndjson; charset=utf-8`, `Transfer-Encoding: chunked`, `cf-cache-status: BYPASS`.
- **Sanitized initial events (`24WZaDdO`):**
  ```json
  {"id":"24WZaDdO","variant":{"key":"standard","name":"Standard","short":"Std"},"speed":"bullet","perf":"bullet","rated":true,"source":"friend","createdAt":1796707586705,"players":{"white":{"user":{"name":"WhitePlayer","id":"whiteplayer"},"rating":2903},"black":{"user":{"name":"BlackPlayer","id":"blackplayer"},"rating":2984}}}
  {"fen":"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1","wc":60,"bc":60}
  {"fen":"rnbqkbnr/pppppppp/8/8/3P4/8/PPP1PPPP/RNBQKBNR b KQkq - 0 1","lm":"d2d4","wc":60,"bc":60}
  ```
- **Observed server behavior:**
  - The initial `SpectatorDescription` (`"id"` present) **omits `"fen"`, `"turns"`, `"status"`, and `"lastMove"`** for ongoing games.
  - Immediately after the description (within milliseconds in the initial flush), Lichess emits the initial board (`lm` omitted) followed by **one `SpectatorPositionUpdate` per played ply** up to the delayed live position (3-ply delay on ongoing games; confirmed on `Z13z2r0c` and `sdK9uATp` against `/game/export/{id}`).
  - There is **no explicit "initial replay complete" marker**.
- **Existing implementation assumption:**
  - `SpectatorSession` marked `_synchronized = True` on the very first position event (ply 0) and discarded intermediate history (`_history_fens` / `_history_moves`), relying solely on a separate `/game/export/{id}` fetch.
  - `WatchGameDialog._poll_stream` announced each queued snapshot with `ply_delta == 1` separately, causing a **speech flood** of every historical move on mid-game join.
- **Assessment:** **Incorrect assumption.**
- **Required changes:**
  - Accumulate stream-confirmed FENs and UCI moves directly inside `SpectatorSession` so history works even when `/game/export/{id}` fails or lags.
  - Batch-drain queued snapshots in `WatchGameDialog._poll_stream` and emit **at most one** initial or catch-up announcement per UI poll tick.
- **Associated tests:** `tests/unit/test_spectator_stream.py`, `tests/unit/test_lichess_spectator.py`.

### 1.2 Clock units (`wc` and `bc`)

- **Classification:** Directly observed across bullet (`24WZaDdO`), rapid (`fwBg35sk`), and classical (`Z13z2r0c` vs `/game/export/Z13z2r0c`).
- **Observed server behavior:**
  - On `/api/stream/game/{id}`, `wc` and `bc` are **integer seconds** (`wc: 60, bc: 60` for 1+0 bullet; `wc: 1768, bc: 1770` matching `/game/export/Z13z2r0c` centisecond clocks `[176762, 177017]`).
- **Existing implementation assumption:**
  - `spectator.py` stored raw `wc`/`bc` into `white_centiseconds`/`black_centiseconds`, and `spectator_dialogs.py` formatted them via `format_clock_centiseconds` (dividing by 100), rendering `1:00` (`60`s) as `0:00` and `29:28` (`1768`s) as `0:17`.
- **Assessment:** **Incorrect assumption (100x unit bug).**
- **Required changes:** Convert `wc`/`bc` from seconds to centiseconds (`round(value * 100)`) in `parse_spectator_event` so `SpectatorSnapshot.white_centiseconds` / `black_centiseconds` are genuinely in centiseconds.
- **Associated tests:** `tests/unit/test_lichess_spectator.py`, `tests/unit/test_spectator_stream.py`.

### 1.3 Game completion, `status` schema, and `initialFen: "startpos"`

- **Classification:** Directly observed (`D79x06l0` mate, `sdK9uATp` resign) + Documented by Lichess (`initialFen`).
- **Sanitized terminal event (`D79x06l0`):**
  ```json
  {"id":"D79x06l0","variant":{"key":"standard","name":"Standard","short":"Std"},"speed":"bullet","perf":"bullet","rated":true,"source":"arena","createdAt":1796707564445,"tournamentId":"kDFJf4Pq","fen":"rnbq1kn1/pppp1Q2/5bp1/8/2B1P3/8/PPPP1PPP/RNB1K1NR b KQ - 0 7","turns":13,"status":{"id":30,"name":"mate"},"winner":"white","players":{"white":{"user":{"name":"WhitePlayer","id":"whiteplayer"},"rating":1470,"ratingDiff":5},"black":{"user":{"name":"BlackPlayer","id":"blackplayer"},"rating":1421,"ratingDiff":-4}}}
  ```
- **Observed server behavior:**
  - On completion (or when connecting to a finished game), Lichess sends a final description object where `"status"` is a **JSON object** `{"id": 30, "name": "mate"}` (or `{"id": 31, "name": "resign"}`), accompanied by `"winner"`, `"fen"`, `"turns"`, `"ratingDiff"`, and optional `"rematch"`, followed immediately by **clean stream EOF** (`eof_reached: true`).
  - Documented by Lichess: `"initialFen"` may be the sentinel `"startpos"`.
- **Existing implementation assumption:**
  - `spectator.py:134` required `"status"` to be a `str`, raising `ValueError("Spectator description contains an invalid status")`, which `StreamRunner` treated as a terminal `PROTOCOL` error instead of game completion (`ENDED`).
  - `spectator.py` passed `"initialFen"` directly to `chess.Board(initial_fen)` without handling `"startpos"`.
  - `winner` was ignored.
- **Assessment:** **Incorrect assumption (critical game-end crash).**
- **Required changes:**
  - Parse `"status"` whether `str` or `Mapping` (`status["name"]`), parse optional `"winner"`, handle `"initialFen": "startpos"`, and surface winner/status in `SpectatorSnapshot` and completion announcements.
- **Associated tests:** `tests/unit/test_lichess_spectator.py`, `tests/unit/test_spectator_stream.py`.

### 1.4 Reconnection replay beyond 128 plies & idle behavior

- **Classification:** Directly observed (`fwBg35sk` reconnect, `Z13z2r0c` 15s silence) + Inferred (>128-ply LRU eviction).
- **Observed server behavior:**
  - Reconnecting to `/api/stream/game/{id}` replays the entire stream from `description` and ply 0 up to the latest delayed position.
  - Between moves, the stream stayed silent for 15+ seconds without emitting empty keepalive lines during the observed window.
- **Existing implementation assumption:**
  - `SpectatorSession._fingerprints` had `deque(maxlen=128)`. In any game exceeding 128 plies (64 moves), reconnecting causes Lichess to replay ply 0 after ply 0 was evicted from the 128-entry window, making `SpectatorSession` accept ply 0 as new and roll the board backwards to move 1.
- **Assessment:** **Incorrect assumption (state-regression defect on >64-move reconnects).**
- **Required changes:** Enforce monotonic ply checks (`turns < previous.turns` rejected for position updates; equal `turns` accepted only when metadata/status/winner/clocks actually change).
- **Associated tests:** `tests/unit/test_spectator_stream.py` (`game_stream_reconnect_over_128_plies.ndjson`).

---

## 2. Arena Tournament Discovery (`GET /api/tournament`, `GET /api/tournament/{id}/games`)

**Classification:** Directly observed (`dHwIktG9`, `kDFJf4Pq`).

- **Observed server behavior:**
  - `GET /api/tournament` returns `application/json` with `"started"`, `"created"`, `"finished"` lists.
  - `GET /api/tournament/{id}/games?moves=false&tags=true` streams NDJSON with `status` as a **string** (`"started"`, `"mate"`, etc.), `variant` as a **string** (`"standard"`), `clock` as `{"initial": 180, "increment": 0}` (seconds), and optional `berserk: true`, `winner`, `flair`.
  - **Cancellation hazard observed on Python 3.13:** Closing an `http.client.HTTPResponse` from another thread while `readline()` is blocked in `_peek_chunked()` raises `AttributeError: 'NoneType' object has no attribute 'peek'`.
- **Existing implementation assumption:**
  - `TournamentGame` / `parse_live_tournament_game` matched the schema well.
  - However, `TournamentDiscoveryService._run` did not catch `AttributeError` on cancelled stream close, crashing the background worker thread; and `LichessStream.iter_events` / `LichessTextStream.iter_lines` could misclassify close-induced `AttributeError`/`ValueError` as `StreamFailure.PROTOCOL`.
- **Assessment:** Schema assumption **correct**; close-cancellation assumption **incorrect**.
- **Required changes:** Guard close-induced `AttributeError`/`ValueError` when `self._closed` or `cancel_event.is_set()` in `client.py` and `tournament_watch.py`.
- **Associated tests:** `tests/integration/test_lichess_client.py`, `tests/unit/test_tournament_watch.py`.

---

## 3. Official Broadcast Endpoints and PGN Stream

### 3.1 Broadcast index, search, event detail, round detail, and OAuth scope

- **Classification:** Directly observed (`qfkdt8mn`, `02SIFgEq`, `6wLeCSS4`, `/api/broadcast/search`).
- **Observed server behavior:**
  - `GET /api/broadcast?nb=100`: Public NDJSON; returns `tour`, `rounds`, `defaultRoundId`, `group`. Rounds include `finished: true` alongside `finishedAt`, `ongoing: true`, `startsAfterPrevious`, `delay`.
  - `GET /api/broadcast/search?q=world&page=1`: Returned **HTTP 200 even unauthenticated** (`maxPerPage: 24`, `Cache-Control: public, max-age=600`), including `round` and `roundToLink` previews.
  - `GET /api/broadcast/{tourId}`, `GET /api/broadcast/-/-/{roundId}`, `GET /api/broadcast/round/{roundId}.pgn?clocks=1`, and `GET /api/stream/broadcast/round/{roundId}.pgn` all returned **HTTP 200 even unauthenticated** for public official broadcasts (`x-accepted-oauth-scopes: ''` on the stream, `study:read` accepted when authenticated). *(Product policy in ChessBeacon intentionally gates remote search/round reads behind `study:read` per existing tests/specs; documented here without silently altering auth policy.)*

### 3.2 Broadcast round detail clock units (`players[*].clock`)

- **Classification:** Directly observed (`xLgOJ6cb`, `02SIFgEq`, `6wLeCSS4`).
- **Sanitized comparison (`02SIFgEq`):**
  - Round detail JSON: `players[0].clock = 139100`, `players[1].clock = 263400`.
  - Same move in round PGN (`21... Nd5`): `{ [%clk 0:23:11] }` (`23*60 + 11 = 1391s = 139100 cs`) and `{ [%clk 0:43:54] }` (`43*60 + 54 = 2634s = 263400 cs`).
- **Existing implementation assumption:**
  - `broadcasts.py:182` executed `round(white_clock * 100)`, assuming `clock` was in seconds and making all round-detail clocks **100x too large**.
- **Assessment:** **Incorrect assumption.**
- **Required changes:** Store `players[*].clock` directly as integer centiseconds (`round(white_clock)`).
- **Associated tests:** `tests/unit/test_lichess_broadcasts.py`.

### 3.3 Broadcast PGN headers, clocks, board numbers, and `broadcast_game_snapshot`

- **Classification:** Directly observed (`xLgOJ6cb`, `02SIFgEq`, `3sfD0xsm`, `1gxji4Y9`).
- **Observed server behavior:**
  - Lichess broadcast PGNs encode round and board number in `[Round "10.20"]` (no `[Board "..."]` tag).
  - Moves carry inline `{ [%eval ...] [%clk 1:30:57] }` or multi-comment `{ [%eval 0.69] } { Inaccuracy... } { [%clk 0:11:33] }` blocks; `python-chess` `node.clock()` extracts `[%clk]` cleanly across multiple comment blocks.
  - Custom starting positions use `[Variant "From Position"]` (note space) with `[FEN "..."]` and `[SetUp "1"]`.
- **Existing implementation assumption:**
  - `broadcast_game_snapshot` discarded `white_clock_centiseconds`, `black_clock_centiseconds`, `white_title`, `black_title`, `white_rating`, `black_rating`, and `initial_fen` (`white_centiseconds=None, black_centiseconds=None`).
  - `parse_broadcast_pgn` only checked `[Board "..."]` (always `None` on Lichess broadcasts), checked `variant not in {"standard", "fromposition"}` without stripping spaces (`"From Position"` -> `"from position"`), and `SpectatorSnapshot.move_number` used `turns // 2 + 1` instead of board fullmove number for custom FENs.
  - `format_clock_seconds` formatted `>= 3600s` as `90:57` instead of `1:30:57`.
- **Assessment:** **Incorrect assumptions.**
- **Required changes:** Preserve clocks, titles, ratings, variant, `initial_fen`, and board number from `[Round "R.B"]`; accept `"From Position"`; compute `move_number` from `initial_fullmove_number` / FEN; format `h:mm:ss` when `>= 3600s`.
- **Associated tests:** `tests/unit/test_lichess_broadcasts.py`, `tests/unit/test_game_clock.py`.

### 3.4 Broadcast PGN stream framing, silence, completion, and correction resync cache

- **Classification:** Directly observed (`xLgOJ6cb` completed, `vRbnvNEi` upcoming, `3sfD0xsm` 24-game live) + Inferred (cache staleness during resync).
- **Observed server behavior:**
  - On initial connection to a live round (`3sfD0xsm`), Lichess dumps all round games (headers, `\n`, single-line movetext with `*` or result, `\n\n`). On subsequent moves, Lichess pushes **only the modified game** (single complete game PGN), not the whole round.
  - On a **completed** round (`xLgOJ6cb`), `/api/stream/broadcast/round/{id}.pgn` sent the completed game and **stayed open silently without EOF** until our client read timeout.
  - On an **upcoming** round (`vRbnvNEi`), the stream returned `200 OK` with **0 lines** and stayed open silently.
  - On a **live classical** round (`3sfD0xsm`), after the initial 24 games and 1 update, **24+ seconds of silence** elapsed with zero keepalive lines.
- **Existing implementation assumption:**
  - `BROADCAST_STREAM_READ_TIMEOUT_SECONDS = 75.0` triggers false reconnect loops every 75s on quiet classical rounds and upcoming rounds.
  - `BroadcastRoundStreamService` has no `connected` state feedback when 0 games have arrived yet.
  - `OfficialBroadcastsDialog._schedule_broadcast_resync` called `discovery.get_round_pgn(round_id)` **without `force_refresh=True`**, hitting a 120-second stale `LichessDataCache` entry instead of fetching the authoritative correction!
  - `iter_broadcast_pgn_games` only flushed a buffered game when `has_moves` was `True`, which would merge header-only entries into the next `[Event ` block.
- **Assessment:** **Incorrect assumptions.**
- **Required changes:**
  - Increase `BROADCAST_STREAM_READ_TIMEOUT_SECONDS` (e.g. `300.0`), track stream connection state so upcoming rounds report connected/waiting cleanly, pass `force_refresh=True` in `_schedule_broadcast_resync`, and flush buffered headers safely on a new `[Event `.
- **Associated tests:** `tests/unit/test_broadcast_stream.py`, `tests/unit/test_broadcast_retry.py`, `tests/unit/test_lichess_broadcasts.py`.

- **Recovery follow-up (2026-12-08):** transient errors and clean EOF during an unfinished round now reconnect automatically with capped exponential backoff; HTTP 429 honors the 60-second minimum cooldown. The reconnect regression test replays existing PGN, applies a later move without losing revision order, then accepts the terminal PGN. Authentication, permission, not-found, and malformed-PGN failures remain terminal.

---

## 4. Authenticated Account Event Stream (`GET /api/stream/event`) and Board API (`OnlineGameSession`)

### 4.1 `/api/stream/event` rapid clean EOF and fixed-delay storm

- **Classification:** Directly observed (4 consecutive attempts across raw TLS, `http.client`, `curl --http1.1`, and `capture_raw_lines`).
- **Observed server behavior:**
  - `GET /api/stream/event` returned `HTTP 200 OK` (`Transfer-Encoding: chunked`, `x-accepted-oauth-scopes: bot:play,board:play,challenge:read`) and sent chunked EOF (`0\r\n\r\n`) after **1.5–2.5 seconds** with zero payload lines on an idle account (`adish2026`).
  - Documented by Lichess: `/api/stream/event` is designed as a persistent NDJSON stream with ~7s keepalives, though servers/proxies may close idle connections cleanly.
- **Existing implementation assumption:**
  - `AccountEventService` used `Backoff.FIXED` (`reconnect_delay=1.0`, `max_reconnects=None`), immediately marking `RECONNECTING` on every clean EOF, causing `workspace_dialog.py` to speak `"Lost connection to Lichess. Reconnecting."`, then `"Reconnected to Lichess."`, flip `policy_service` to `account_activity_unknown`, and call `_refresh_lichess_lists()` **every ~2.6 seconds indefinitely**.
- **Assessment:** **Incorrect assumption (causes infinite speech & request storm when server closes idle `/api/stream/event` cleanly).**
- **Required changes:**
  - Use bounded **exponential backoff** (`Backoff.EXPONENTIAL`, capped at `60.0`s) in `AccountEventService` (and `OnlineGameStreamService` / `SpectatorStreamService`), and avoid spamming `"Lost connection..."` / list-refresh storms on clean idle EOFs unless an actual transport failure or sustained disconnection occurs (while still marking `account_activity_unknown` until refreshed as required by fair-play policy!).
- **Associated tests:** `tests/unit/test_lichess_streams.py`, `tests/unit/test_stream_contracts.py`.

### 4.2 `OnlineGameSession` clock units, pre-start/post-game clock ticking, and AI opponents

- **Classification:** Documented by Lichess (`gameFull` / `gameState` OpenAPI schema) + Unverified live (read-only constraint prohibited starting live Board API games).
- **Documented behavior vs existing implementation:**
  - `gameFull.clock.initial` and `gameFull.clock.increment` (plus `gameState.winc`/`binc`) are in **milliseconds** (`300000`, `3000`), whereas `online_session.py` converted `increment` as raw seconds (`float(increment)` -> `3000.0`s instead of `3.0`s).
  - `OnlineGameSession._commit_state` updated `OnlineClock` as actively ticking even when `snapshot.status != "started"` (game finished) or before both sides had played move 1 (`len(snapshot.moves) < 2`), causing `OnlineClock.remaining_white`/`remaining_black` to tick down to `0:00` after resignation/mate.
  - `OnlineGameSession._apply_full` rejected `gameFull` if a player dict lacked `"id"` (e.g., Lichess AI opponent `{"aiLevel": 3}`).
- **Required changes:** Convert `clock.increment` from ms (`/ 1000.0`), support `winc`/`binc`, freeze `OnlineClock` when `status != "started"` or `len(moves) < 2`, and handle AI opponents (`aiLevel`) cleanly.
- **Associated tests:** `tests/unit/test_lichess_online_session.py`.

---

## 5. Summary Matrix

| Area | Empirical Finding | Existing Assumption | Fixed? |
| ---- | ----------------- | ------------------- | ------ |
| `HTTPResponse.close()` race | `AttributeError` in `_peek_chunked` on cross-thread close | Only `OSError`/`ValueError` possible | Yes |
| `/api/stream/game/{id}` `status` | Dict `{"id": 30, "name": "mate"}` + `winner` | Always `str` | Yes |
| `/api/stream/game/{id}` `wc`/`bc` | Integer **seconds** | Centiseconds (100x too small) | Yes |
| `/api/stream/game/{id}` `initialFen` | Can be `"startpos"` | Always valid FEN | Yes |
| `/api/stream/game/{id}` replay | Replays ply 0..N; >128 plies evicts LRU | 128-entry LRU sufficient; single-move speech | Yes |
| `/api/broadcast/-/-/{roundId}` `clock` | **Centiseconds** | Seconds (100x too large) | Yes |
| `broadcast_game_snapshot` | Clocks/ratings/titles/board# available in PGN | Discarded (`None`) | Yes |
| Broadcast PGN stream | Silent 24s+; no EOF on completed/upcoming; `[Round "R.B"]` | 75s read timeout; `[Board]` tag | Yes |
| Broadcast correction resync | Needs fresh round PGN | Cached for 120s | Yes |
| `/api/stream/event` EOF | Clean EOF after ~1.6s when idle | `Backoff.FIXED` 1s + immediate speech/refresh | Yes |
| Board API clocks & AI | `clock.increment` in ms; clocks stop at game end | `increment` as s; clocks tick forever | Yes |

## Clock measurement freshness and running side

`online_session.py` captures a local monotonic receipt timestamp as soon as a validated event is applied, before any delayed wx presentation. Online `gameState` clock values are accepted together and rebase only when clock identity or turn changes; repeated/replayed values do not restart the countdown. Terminal events freeze clocks even if they omit clock fields. Reconnect marks the retained reading stale until distinct clock data arrives.

The public stream's rounded `wc`/`bc` fields are not a safe active-side signal for a delayed board: upstream `ApiMoveStream.scala` constructs the delayed position and clock values at different points, while its JSON update contains no current running color. The local reading therefore remains estimated/retained with a one-second precision and no side decrement. This is a deliberate accuracy limit; it does not bypass the three-ply delay.

Official broadcast PGN changes carry move clock annotations but no documented heartbeat or running flag. `BroadcastRoundSession` treats the side to move as running as soon as it has clock values and a usable position, and anchors the countdown from the round-detail `thinkTime` (the server's elapsed thinking seconds) refreshed about every 15 seconds, so the display does not depend on when a PGN update reached the client; the PGN annotation remains the anchor on each move, a distinct measurement rebases it, and a detail payload can re-anchor a clock only when its FEN and last move match the confirmed PGN. If the details show a later ply, ChessBeacon checks one round PGN export for a validated continuation. Historical `%clk` values remain fixed at their recorded ply. The bounded, read-only two-sample probe is `python scripts/lichess_probes/probe_clock_synchronization.py --round-id <roundId> --interval 10`; see [the clock behavior record](clock_synchronization.md#empirical-lichess-behavior).
