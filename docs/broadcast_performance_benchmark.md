# Broadcast update benchmark

Run with `python scripts/benchmark_broadcast_updates.py --queue-capacity N`. The comparison below holds event parsing, queue implementation and bounded 256-event dispatch constant and varies only the queue capacity: 256 models the earlier overflow threshold, while 2048 is the current production capacity. These are synthetic queue measurements, not a test against Lichess or a timing of wx/NVDA painting.

| Scenario | Queue capacity | Game updates processed / requested | Peak queue | Total processing (ms) | Median drain call (ms) | Render estimate | Peak traced memory (bytes) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 game | 256 | 1 / 1 | 1 | 0.135 | 0.0169 | 1 | 3,122 |
| 1 game | 2048 | 1 / 1 | 1 | 0.220 | 0.0203 | 1 | 3,122 |
| 20 games | 256 | 20 / 20 | 20 | 0.441 | 0.0260 | 1 | 22,470 |
| 20 games | 2048 | 20 / 20 | 20 | 0.476 | 0.0270 | 1 | 22,470 |
| 100 games | 256 | 100 / 100 | 100 | 2.051 | 0.1049 | 1 | 87,358 |
| 100 games | 2048 | 100 / 100 | 100 | 2.544 | 0.1193 | 1 | 87,358 |
| 500 games | 256 | 0 / 500 | 256 | 5.494 | 0.0070 | 1 error batch | 202,662 |
| 500 games | 2048 | 500 / 500 | 500 | 10.992 | 0.3120 | 2 | 396,930 |
| 1,000-update burst | 256 | 0 / 1,000 | 256 | 5.371 | 0.0074 | 1 error batch | 179,150 |
| 1,000-update burst | 2048 | 1,000 / 1,000 | 1,000 | 32.596 | 0.4322 | 4 | 644,200 |

The legacy-size queue reports lower total time on the larger fixtures because it overflows, clears queued history and emits one terminal error. It therefore does not complete the workload. At capacity 2048, all 500 initial games and all 1,000 burst updates are preserved. The render estimate is one snapshot/render opportunity per drained batch; it compares with one opportunity per event and does not measure actual control painting. `tracemalloc` peak memory includes the synthetic models, queue and event list during a scenario. Timings are single-run observations and are not a performance guarantee.
