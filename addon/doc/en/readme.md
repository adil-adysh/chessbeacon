# ChessBeacon

ChessBeacon is a keyboard-first NVDA add-on for offline chess, PGN review, and local UCI engine analysis. Press **NVDA+Alt+C** to open the chess board.

Install Stockfish or another UCI-compatible engine, then choose its executable in the **Engine analysis** section. Analysis runs locally for offline positions and completed-game review. Online game positions are not sent to an engine.

Engine results include candidate moves, evaluations, and principal variations. Select a candidate and use the variation controls to step through its temporary board. See the [engine integration guide](engine_integration.html) for setup, controls, and limitations.
# ChessBeacon

ChessBeacon is a keyboard-first NVDA add-on for offline chess, PGN review, local UCI engine analysis and standard Lichess online games. Offline boards and PGN review work without an account or network connection.

Press **NVDA+Alt+C** to open ChessBeacon. **Watch an Arena game** browses public Arena spectators. **Browse official broadcasts** is a separate read-only browser for official Lichess broadcasts. It supports public event discovery and local filters while signed out; remote search, event and round details, completed-round PGN export and live round updates require Lichess OAuth permission `study:read`. ChessBeacon uses its existing browser authorization and does not ask for your Lichess password.

In Official broadcasts, Enter opens the highlighted event or round. Escape, Alt+Left and Back return to the previous browsing level. The separate **Broadcast command** field accepts:

- `events [live|upcoming|completed] [text]`
- `player <name> [color white|black]`
- `games [unfinished|white won|black won|draw]`
- `round <id|name|number|latest>`
- `sort recent`
- `open <Lichess URL>`

Use **Recently watched** to reopen a saved broadcast game identity. The preference stores event, round and game names/IDs only. Event details are read on request. Live game updates, round reconciliation and PGN parsing run off NVDA's UI thread; the broadcast session preserves confirmed games while reconnecting. Broadcast games are read-only, and analysis remains subject to ChessBeacon's existing account-wide fair-play policy.

See [the project README](https://github.com/adil-adysh/chessbeacon) and the installed NVDA accessibility checklist in `docs/nvda_accessibility_test_checklist.md` for setup and current validation status.
