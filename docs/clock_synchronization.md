# Server-synchronized clock behavior

ChessBeacon keeps local/offline clocks authoritative in `offline.clock.GameClock`. Remote clocks use the framework-independent `application.SynchronizedClock`; sessions own their measurements and lifecycle, while the existing wx timer reads snapshots for display. Clock reads do not change chess positions, source revisions, focus, history cursors, or engine analysis targets. A displayed zero is only a clamped estimate; only an authoritative server result finishes a remote game.

`sessions.broadcast_clocks.BroadcastRoundClocks` owns official broadcast clock policy. It converts PGN and round-detail values into synchronized readings and handles clock lifecycle. `BroadcastRoundSession` confirms game history, schedules network work, and applies clock observations under the same lock as position updates. The clock component receives confirmed positions and cannot advance the game cursor.

## Time control formats

`chess_core.time_control` parses the PGN `TimeControl` tag. It accepts base time, per-move increment, colon-separated periods, the Lichess World Championship tag, and recognized untimed, delay, and hourglass forms. PGN values are in seconds unless the tag explicitly supplies minutes. The schedule is shown in the watcher and read by `clock status` when recognized. Unknown tags cannot change the countdown.

The World Championship schedule has 120 minutes per player for 40 moves, then 30 minutes for the remainder with 30 seconds added per move from move 41. Each player's period changes after that player's own 40th move. Lichess's recorded `%clk` and round-detail clock values already include any time granted. ChessBeacon uses those balances directly. When a PGN still carries a clock from the previous period, the watcher labels it as last reported and waits for a fresh annotation or round detail that matches the confirmed position. Delay and hourglass formats use reported values because a one-sided countdown is insufficient to reproduce those clock rules. [FIDE World Championship rules](https://worldchampionship.fide.com/news/gukesh-and-sindarov-set-for-world-championship-showdown-MCRGBD2KSGD5CCFCNOWGIYY2ZUKQ) · [PGN specification](https://www.saremba.de/chessgml/standards/pgn/pgn-complete.htm#c9.6)

## Measurement contracts

`ClockMeasurement` stores both colors in integer milliseconds, game and source identity, measurement revision/identity, monotonic receipt time, optional server timestamp, active color, running state, history ply, source precision and freshness. Missing values remain `None`. `SynchronizedClock` takes one monotonic sample for both colors, derives elapsed time from the stored baseline rather than subtracting on timer ticks, rejects stale revisions and duplicate measurement identities, and accepts real server corrections even when a correction increases a clock.

| Source | Wire unit | Internal precision | Running-side policy |
| --- | --- | --- | --- |
| Authenticated Board API | `wtime` / `btime`: milliseconds; `winc` / `binc`: milliseconds | 1 ms | Use the validated authoritative turn only while the server reports the game started. Increment is not applied locally. |
| Public spectator and Arena stream | `wc` / `bc`: rounded seconds | 1,000 ms | Keep the last reading as a fixed historical/delayed value. Do not decrement it or infer a live running side from the delayed FEN. |
| Official broadcast round details | `players[*].clock`: centiseconds (post-move) and `thinkTime`: elapsed thinking seconds for the side to move | 10 ms | Live remaining for the side to move is `clock - thinkTime`; the payload is refreshed about every 15 seconds and re-anchors the countdown. |
| Official broadcast PGN | `%clk`: seconds, parsed as a duration; `%emt`: elapsed-move seconds when present | Rounded to integer milliseconds | Fallback anchor between round-detail refreshes: the annotation is the post-move remaining time, each distinct move measurement rebases it, and updates that only change the paused side keep the running side's anchor. The PGN itself carries no event timestamp, so the server think time above is the primary anchor. |
| Historical PGN | `%clk` and optional `%emt` per move | Fixed integer milliseconds | Never decremented. `clock history` reads the reviewed ply. `T` and `clock live` read the live source independently. |

`application.pgn_clocks.read_pgn_clocks` is the shared annotation reader for broadcast and spectator PGNs. It carries forward recorded balances and keeps elapsed move time on the annotated ply. Broadcast PGNs retain centisecond precision and the latest annotation ply for each player. Spectator PGNs retain millisecond precision.

`thinkTime` is the server's elapsed thinking time for the side to move, published in the round-detail JSON. A 2026-12-10 sample on round `S4C6oJ1k` showed it advancing once per second (27, 33, 39, 44, 49, 55 over 28 seconds) while the player clocks stayed at their post-move values (White 2,633,000 ms, Black 2,060,000 ms) and the position did not change. The live remaining time for the side to move is therefore `clock - thinkTime`; the round-detail clock alone is only the post-move snapshot. ChessBeacon refreshes that payload about every 15 seconds while a watched round has a live game and re-anchors the countdown from it, so the clock no longer depends on when a PGN update happened to reach the client. A round detail re-anchors the clock only when its full FEN and last move match the confirmed PGN. This distinguishes repeated moves and positions at different plies. Clock refresh also works for ongoing games whose PGN has no clock annotations. Replayed PGN annotations for the same position preserve the newer server clock anchor.

## Lifecycle and presentation

Fresh Board API events rebase a countdown. Repeated event values do not restart it. Reconnect and transport failure mark the last observation stale; a new, distinct server measurement restores a new baseline. Terminal events apply any final clock values and history ply included in the authoritative update, then freeze the reading; when no clock is included, they freeze the last values. Reaching zero does not generate a result. Broadcast round clocks are kept per game and every live game is on the clock for its side to move as soon as a measurement with clock values arrives, not only after a later move. Repeated identical updates keep their measurement identity and do not restart the countdown, and an update that changes only the paused side`s value keeps the running side's anchor, so a countdown cannot jump back up. Missing source values remain unavailable rather than becoming zero.

The official broadcast round reader reconnects automatically after transient transport errors and unexpected EOF while a game is unfinished. Retries use capped exponential backoff and continue until the round is closed, the user changes rounds, or Lichess returns a terminal authentication, permission, not-found or protocol error. HTTP 429 responses honor `Retry-After` with at least the Lichess cooldown. Reconnected PGNs are deduplicated by game identity and content while newer moves keep advancing monotonically.

`presentation.game_clock.project_clock_reading` is the shared display and speech formatter. It names synchronized, estimated, stale, retained, historical and unavailable values. The online timer updates only the clock label and can emit the existing once-per-threshold low-time warning for the user's own fresh, running online clock. The spectator/broadcast timer re-projects the clock text each second so the running side visibly counts down between server events, without rebuilding squares or moving focus. The label is bound to the game source position: at the latest confirmed position it shows the ticking live reading even when the cursor is pinned there, an older reviewed ply keeps its confirmed historical reading, and a temporary engine line or analysis branch neither hides the clock nor binds it to the hypothetical board (which has no clock of its own). They do not announce a value every second. Existing offline timer and warnings remain locally authoritative.

On Watch Live and Official Broadcast boards:

- `T`, `clock`, and `clock live` read both current game clocks, including while reviewing history.
- `clock history` reads the recorded clock values at the reviewed ply when available.
- `live` / `return live` moves the board to the newest received position.
- `sync` / `status` reports whether the board follows the latest received position and whether the source is connected/synchronized.

Clock labels are refreshed independently from board rendering. Reading clocks does not submit a network request.

## Empirical Lichess behavior

The current [`ApiMoveStream.scala`](https://github.com/lichess-org/lila/blob/master/modules/round/src/main/ApiMoveStream.scala) source sets the public delay to three plies for eligible clocked, playable games. Initial delayed positions are paired with reconstructed clock history; live move events use the game's current clock values before the stream's delay window emits them. The JSON contains FEN, last move, and rounded-second `wc` / `bc`, but no active-color or clock-running field. Clock and board can therefore refer to different moments. ChessBeacon does not attempt to defeat that delay or claim an exact public-spectator countdown.

The official Lichess API documents a streaming round-PGN endpoint, and Lichess broadcast help says it provides faster updates than polling the round PGN. Those updates remain move/annotation updates, not a documented continuous clock feed. A configured broadcast delay also means relay arrival is not the tournament's exact move time ([API reference](https://lichess-org.github.io/api/), [broadcast help](https://lichess.org/broadcast/help)).

On 2026-12-08, the opt-in read-only probe `python scripts/lichess_probes/probe_clock_synchronization.py --round-id vRbnvNEi --interval 10` made exactly two public round-detail requests 10.21 seconds apart. In the selected ongoing game, the FEN, last move and raw `clock` values remained unchanged (`531200`, `580600`), while raw `thinkTime` changed from `63` to `73`. That change of exactly ten over 10.21 seconds is what later identified `thinkTime` as elapsed thinking seconds for the side to move; the probe itself only reports the raw fields. The 2026-12-10 sample above is the confirming measurement used by the implementation.

## Verification boundaries

Deterministic tests cover baseline math, delayed timer reads, turn changes, corrections, duplicate/replayed events, source replacement, lifecycle freezing, unit normalization, PGN clock history, historical fixed readings, and presentation labels. Full package and installed-NVDA acceptance remains necessary for actual speech, focus and native timer behavior. See [the accessibility checklist](nvda_accessibility_test_checklist.md) for the recorded run.


## Unified clock queries and authority (CB-54 to CB-63)

- **`T`, `c`, `clock`, `clock live`, and the Read clock button** always announce both White and Black current game clocks (or final recorded clocks for a completed game) without modifying the board, history cursor, analysis branch, engine preview, or keyboard focus.
- **`clock history`** explicitly queries recorded historical clocks at the currently viewed ply, and **`clock status`** adds source, freshness, and observation age details.
- **Completed and initial broadcast clocks**: `BroadcastRoundSession.install_completed_games()` initializes frozen `ClockState.COMPLETED` clocks from available PGN clock annotations, and initial live broadcast snapshots expose available clocks immediately as `Estimated clocks` without fabricating a running countdown.
- **Disconnection and missing fields**: `SynchronizedClock.mark_stale()` / `mark_reconnecting()` freezes local extrapolation and preserves the last confirmed baseline separately, while `OnlineGameSession` marks the clock stale when an authoritative move arrives without clock fields and marks the clock `COMPLETED` on every terminal event.
- **Explicit both-side's presentation**: `project_clock_reading()` always reports both White and Black (explicitly announcing `"clock unavailable"` when one side is missing), and `T` works from both board squares and non-text engine controls.
