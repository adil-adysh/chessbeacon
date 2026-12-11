# Accessible Lichess for NVDA

ChessBeacon is a keyboard-first NVDA add-on for offline chess, PGN review, local UCI engine analysis and standard Lichess online games. Offline play supports a freeform analysis board, local two-player games, games against a configured UCI engine, optional clocks, PGN save/resume, and multi-game PGN review. Offline features do not require a network connection or account.

## Install

Build `accessibleLichess-0.1.0.nvda-addon` as described below, then open the file in Windows and approve NVDA's add-on installer. Restart NVDA when prompted.

Press **NVDA+Alt+C** to open the ChessBeacon main menu. Choose **Continue a game**, **New offline game**, **Play online**, **My games**, **Watch an Arena game**, **Browse official broadcasts**, **Review a game or analyze a position**, **Lichess account**, **Settings**, or **Help**. New offline game always opens new-game setup; use Continue a game to resume. **My games** lists your synchronized Lichess games locally with filtering, sorting, incremental older-game loading, review, and PGN export without manually typing game IDs. Watch an Arena game lists current public Lichess tournaments. Official broadcasts is a separate browser for Lichess broadcasts, including the World Chess Championship when Lichess publishes it: filter the public event list while signed out, or sign in once to use paged search, open an event's full round list, filter rounds and games by player, then watch a live game or review a completed round on a read-only board. Broadcast search, event and round details, round PGN export and live round updates require Lichess OAuth `study:read`; older connections are asked to authorize the additional scope. No Lichess password is entered into ChessBeacon. Returning to the menu hides the workspace without closing its game session.

## Board interaction

The board uses an 8×8 grid of labeled square buttons and Lichess Blind Mode's core keyboard conventions. Arrow keys navigate spatially; **Space** selects and moves pieces on the offline board; **O**, **C**, **L**, **M**, and **F** announce the square, last capture, last move, legal moves, and board orientation. Use **I** for square/piece/rank/file commands. See [docs/keyboard_commands.md](docs/keyboard_commands.md) for the full command reference.

The **Offline game** controls create a local or engine-opponent game, pause/resume, undo, resign, restart, claim an available draw, save a PGN, and load a PGN collection for review or resume. New Game settings include player color (including random), engine strength, optional time and increment, names, and board auto-flip. A game restored from PGN starts paused; offline time does not run while ChessBeacon is closed. The freeform analysis board remains available separately.

Engine-opponent moves use the UCI `play` operation and are validated against the current session revision before acceptance. Engine analysis is a separate feature: it is available on the analysis board, completed-game review, and paused engine-opponent practice games. It remains disabled throughout local human-vs-human games, including while paused. Engine startup/search failure pauses a computer game without assigning a result and exposes retry. PGN parsing and writing run on background workers; malformed entries do not replace the current game.

PGN review remains read-only and supports previous/next move navigation. Local engine analysis is available for offline play, PGN review, and public spectator games without checking Lichess account activity. Engine recommendations remain disabled when the current source is your own active or correspondence game. Manage your Lichess sign-in once from **Lichess account** on the main menu (or when prompted by a protected action) to authenticate in your browser, automatically restore saved credentials across restarts, challenge players, resume standard games, submit moves, read clocks, and synchronize completed games. Online state follows Lichess server streams, while downloaded game lists, broadcast indexes, and completed PGNs are cached persistently in `redb` (separately from Windows Credential Manager tokens) for instant offline/reopened browsing; on unsupported runtimes without 64-bit Python 3.12+ (such as pre-2026 32-bit NVDA releases), ChessBeacon degrades cleanly to in-memory caching. PGN parsing errors leave the current position unchanged.

Review & Analyze opens a separate local workspace for PGN files and position analysis. It does not connect to Lichess or reuse the Play Online board. The gameplay workspace retains the offline game, online game, and settings. Watch Live, Official broadcasts, My games, and Lichess account remain independent main-menu flows managed by the shared application platform (`nvda_integration.py` / `LichessPlatform`). Opening Play Online or My Games automatically displays available local data and synchronizes in the background. Active-game protection blocks sign-out while a competitive game is playing. See [docs/ui_navigation.md](docs/ui_navigation.md) for navigation, focus, account, and session details, and [docs/lichess_platform_report.md](docs/lichess_platform_report.md) for the platform architecture and deliverables.

Opening a local game selects Play automatically. PGN and eligible spectator positions open in Analyze without requiring a mode command; hypothetical moves use an independent branch and do not require an installed engine. Online games switch to Play after their first server-authoritative position arrives. Engine assistance remains a separate permission from board navigation and hypothetical branch editing.

Live spectator and broadcast boards follow confirmed positions automatically while preserving a pinned historical review or analysis variation. Clock and metadata updates refresh their own controls without invalidating the engine target or rebuilding the board. The Settings page includes one app-wide speech verbosity choice and shared chess sound controls with a preview; the bundled original synthesized pack works offline. Optional user packs can be selected from a local folder. See [keyboard commands](docs/keyboard_commands.md), [live board synchronization](docs/live_board_synchronization.md) and [board sound architecture](docs/board_sound_architecture.md).

Online clocks use server measurements and a local monotonic countdown where the source identifies the running side. Public spectator clocks are rounded and paired with an intentionally delayed board, so ChessBeacon labels them estimated and does not infer the active side from that delayed FEN. Official broadcast estimates start only after a confirmed move provides a clock baseline and next side. Read `T` for the current or reviewed historical clock, use `clock live` to read the live value while reviewing, `live` to return to the latest received position, and `sync` to check whether the board is following it. See [clock synchronization](docs/clock_synchronization.md).

## Development

Requires Python 3.12 or newer on 64-bit Windows (`win_amd64`) for the vendored `redb` (`0.6.0`) storage extension; pre-2026 32-bit NVDA runtimes degrade safely to in-memory caching. `python-chess` 1.11.2, `redb` 0.6.0 (`MIT OR Apache-2.0`), and `pytz` 2026.6 (`MIT`) are bundled with their licenses because NVDA does not install Python package dependencies when an add-on is installed. See [docs/redb_migration_report.md](docs/redb_migration_report.md) for runtime compatibility and storage architecture details.

```powershell
python -m pip install pytest ruff scons markdown
python -m pytest
python -m ruff check addon/globalPlugins/accessibleLichess tests scripts
scons
```

The NVDA dialog and native audio backend require a running NVDA instance and are not verified by Python unit tests. Tests cover chess rules, offline sessions and clocks, PGN persistence, mocked UCI requests, fair-play policy, mocked Lichess HTTP/stream clients, semantic sound routing and fake-player playback. Real Stockfish, Lichess account authorization, Credential Manager behavior, focus, sound and speech still require manual NVDA acceptance. See [docs/nvda_accessibility_test_checklist.md](docs/nvda_accessibility_test_checklist.md) for the gameplay checks.

## Scope

Broadcast round browsing is available for Lichess official events; live game positions follow whole-game PGN updates from Lichess and may lag behind the playing site. Completed rounds load their PGN without a persistent live stream. Round browsing does not include Arena tournaments, which remain in Watch Live. Matchmaking, puzzles and MCP are not implemented. Online play currently supports standard chess and direct challenges. See [docs/roadmap.md](docs/roadmap.md) and the [engine integration guide](docs/engine_integration.md).
