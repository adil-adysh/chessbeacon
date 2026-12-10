# Server-synchronized clock behavior

ChessBeacon keeps local/offline clocks authoritative in `offline.clock.GameClock`. Remote clocks use the framework-independent `application.SynchronizedClock`; sessions own their measurement's and lifecycle, while the existing wx timer reads snapshots for display. Clock reads do not change chess positions, source revisions, focus, history cursors, or engine analysis targets. A displayed zero is only a clamped estimate; only an authoritative server result finishes a remote game.

## Measurement contracts

`ClockMeasurement` stores both colors in integer milliseconds, game and source identity, measurement revision/identity, monotonic receipt time, optional server timestamp, active color, running state, history ply, source precision and freshness. Missing values remain `None`. `SynchronizedClock` takes one monotonic sample for both colors, derives elapsed time from the stored baseline rather than subtracting on timer ticks, rejects stale revisions and duplicate measurement identities, and accepts real server corrections even when a correction increases a clock.

| Source | Wire unit | Internal precision | Running-side policy |
| --- | --- | --- | --- |
| Authenticated Board API | `wtime` / `btime`: milliseconds; `winc` / `binc`: milliseconds | 1 ms | Use the validated authoritative turn only while the server reports the game started. Increment is not applied locally. |
| Public spectator and Arena stream | `wc` / `bc`: rounded seconds | 1,000 ms | Keep the last reading as a fixed historical/delayed value. Do not decrement it or infer a live running side from the delayed FEN. |
| Official broadcast round details | `players[*].clock`: centiseconds (post-move) and `thinkTime`: elapsed thinking seconds for the side to move | 10 ms | Live remaining for the side to move is `clock - thinkTime`; the payload is refreshed about every 15 seconds and re-anchors the countdown. |
| Official broadcast PGN | `%clk`: seconds, parsed as a duration; `%emt`: elapsed-move seconds when present | Rounded to integer milliseconds | Fallback anchor between round-detail refreshes: the annotation is the post-move remaining time, each distinct move measurement rebases it, and updates that only change the paused side keep the running side's anchor. The PGN itself carries no event timestamp, so the server think time above is the primary anchor. |
| Historical PGN | `%clk` and optional `%emt` per move | Fixed integer milliseconds | Never decremented. `T` reads the reviewed ply; `clock live` reads the live source independently. |

`thinkTime` is the server's elapsed thinking time for the side to move, published in the round-detail JSON. A 2026-12-10 sample on round `S4C6oJ1k` showed it advancing once per second (27, 33, 39, 44, 49, 55 over 28 seconds) while the player clocks stayed at their post-move values (White 2,633,000 ms, Black 2,060,000 ms) and the position did not change. The live remaining time for the side to move is therefore `clock - thinkTime`; the round-detail clock alone is only the post-move snapshot. ChessBeacon refreshes that payload about every 15 seconds while a watched round has a live game and re-anchors the countdown from it, so the clock no longer depends on when a PGN update happened to reach the client. A detail payload whose last move is older than the confirmed stream position is ignored so it cannot roll the clock back.

## Lifecycle and presentation

Fresh Board API events rebase a countdown. Repeated event values do not restart it. Reconnect and transport failure mark the last observation stale; a new, distinct server measurement restores a new baseline. Terminal events apply any final clock values and history ply included in the authoritative update, then freeze the reading; when no clock is included, they freeze the last values. Reaching zero does not generate a result. Broadcast round clocks are kept per game and every live game is on the clock for its side to move as soon as a measurement with clock values arrives, not only after a later move. Repeated identical updates keep their measurement identity and do not restart the countdown, and an update that changes only the paused side`s value keeps the running side's anchor, so a countdown cannot jump back up. Missing source values remain unavailable rather than becoming zero.

The official broadcast round reader reconnects automatically after transient transport errors and unexpected EOF while a game is unfinished. Retries use capped exponential backoff and continue until the round is closed, the user changes rounds, or Lichess returns a terminal authentication, permission, not-found or protocol error. HTTP 429 responses honor `Retry-After` with at least the Lichess cooldown. Reconnected PGNs are deduplicated by game identity and content while newer moves keep advancing monotonically.

`presentation.game_clock.project_clock_reading` is the shared display and speech formatter. It names synchronized, estimated, stale, retained, historical and unavailable values. The online timer updates only the clock label and can emit the existing once-per-threshold low-time warning for the user's own fresh, running online clock. The spectator/broadcast timer re-projects the clock text each second so the running side visibly counts down between server events, without rebuilding squares or moving focus. The label is bound to the game source position: at the latest confirmed position it shows the ticking live reading even when the cursor is pinned there, an older reviewed ply keeps its confirmed historical reading, and a temporary engine line or analysis branch neither hides the clock nor binds it to the hypothetical board (which has no clock of its own). They do not announce a value every second. Existing offline timer and warnings remain locally authoritative.

On Watch Live and Official Broadcast boards:

- `T` or `clock` reports the current viewed historical clock when that ply has a `%clk` entry; otherwise it says no historical value was recorded.
- `clock live` explicitly reads the most recent live source reading even while reviewing history.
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
