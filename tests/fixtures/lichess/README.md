# Lichess API Empirical & Synthetic Test Fixtures

All fixtures in this directory are deterministic, sanitized inputs for offline CI tests.

## Real Captured Fixtures (`real/`)

Captured on 2026-12-08 against `https://lichess.org` using `scripts/lichess_probes/`. All credentials, OAuth headers, cookies, and personal flairs were stripped; live player usernames on casual/Arena/TV games were anonymized while preserving exact wire schemas, types, units, FENs, and PGN formatting.

| File | Origin Endpoint | Meaning |
| ---- | --------------- | ------- |
| `game_stream_midgame_bullet.ndjson` | `GET /api/stream/game/24WZaDdO` | Initial `description` (omits `fen`/`status`) followed by ply-0..24 replay burst; `wc`/`bc` are integer seconds (`60`, `59`, ...). |
| `game_stream_finished_mate.ndjson` | `GET /api/stream/game/D79x06l0` | Completed Arena bullet game replay ending with final description `status: {"id": 30, "name": "mate"}`, `winner: "white"`, `ratingDiff`, and clean EOF. |
| `game_stream_finished_resign.ndjson` | `GET /api/stream/game/sdK9uATp` | Completed bullet game replay ending with `status: {"id": 31, "name": "resign"}`, `winner: "white"`, `rematch`, and clean EOF. |
| `game_export_classical.json` | `GET /game/export/Z13z2r0c` | JSON game export showing centisecond `clocks` array matching `wc`/`bc` integer seconds on `/api/stream/game/Z13z2r0c`. |
| `tournament_games.ndjson` | `GET /api/tournament/dHwIktG9/games?moves=false&tags=true` | Live Arena tournament game summaries (`status: "started"` as string, `berserk`, `clock` in seconds). |
| `broadcast_index.ndjson` | `GET /api/broadcast?nb=3` | Public NDJSON official broadcast index lines with `tour`, `rounds`, `defaultRoundId`, `finished`, `finishedAt`. |
| `broadcast_search_page.json` | `GET /api/broadcast/search?q=world&page=1` | Broadcast search page (`maxPerPage: 24`, `currentPageResults`, `roundToLink`). |
| `broadcast_round_details_live.json` | `GET /api/broadcast/-/-/02SIFgEq` | Ongoing official broadcast round details with `delay`, `thinkTime`, `lastMove`, and `players[*].clock` in centiseconds (`139100` = `0:23:11`). |
| `broadcast_round_details_completed.json` | `GET /api/broadcast/-/-/xLgOJ6cb` | Completed single-game broadcast round details (`finished: true`, `finishedAt`, `status: "½-½"`, `clock` in centiseconds). |
| `broadcast_single_completed.pgn` | `GET /api/broadcast/round/xLgOJ6cb.pgn?clocks=1` | Completed single-game broadcast PGN with `[%eval]` and `[%clk]` annotations and `[Round "1.1"]`. |
| `broadcast_upcoming_initial.pgn` | `GET /api/broadcast/round/vRbnvNEi.pgn?clocks=1` | Upcoming broadcast round PGN before move 1 (`*` result only). |
| `broadcast_multi_game_and_update.pgn` | `GET /api/stream/broadcast/round/3sfD0xsm.pgn` | Multi-game broadcast PGN stream chunk showing initial games followed by a single-game incremental update (`SzL4kCPI`). |

## Synthetic Defensive Fixtures (`synthetic/`)

Deterministic synthetic payloads covering protocol edge cases, error/exceptional scenarios, and authenticated Board API events that cannot be safely triggered or were not naturally observed during read-only live probing.

| File | Scenario |
| ---- | -------- |
| `game_stream_reconnect_over_128_plies.ndjson` | Reconnect replay of >128 plies (tests monotonic ply guard when LRU fingerprint window would otherwise evict ply 0). |
| `game_stream_custom_startpos.ndjson` | Spectator game starting with `initialFen: "startpos"` and custom `fromPosition` FEN with black to move and fullmove > 1. |
| `game_stream_heartbeats_and_fragments.ndjson` | Blank keepalive lines, whitespace-only lines, and fragmented chunk boundaries across UTF-8/JSON lines. |
| `broadcast_corrected_pgn.pgn` | Authoritative round PGN correcting a divergent move in an earlier broadcast stream update. |
| `broadcast_custom_fen_and_missing_meta.pgn` | Broadcast PGN with `[Variant "From Position"]`, `[FEN]`, `[SetUp "1"]`, multi-block `{ [%eval] } { comment } { [%clk] }` annotations, `[Round "4.12"]`, and minimal metadata. |
| `board_game_full_and_state.ndjson` | Board API `gameFull` (millisecond `clock.initial`/`increment`, `aiLevel` opponent) and `gameState` (`wtime`/`btime`/`winc`/`binc`, `wdraw`/`bdraw`, terminal `status`). |
| `game_stream_revision_only_and_duplicate.ndjson` | Synthetic spectator sequence with an initial position, a duplicated move event, two confirmed moves, and newer clock snapshots at unchanged positions. |
