# Accessible Lichess for NVDA

ChessBeacon is a keyboard-first NVDA add-on for offline chess, PGN review, local UCI engine analysis and standard Lichess online games. Offline chess remains available without a network connection or account.

## Install

Build `accessibleLichess-0.1.0.nvda-addon` as described below, then open the file in Windows and approve NVDA's add-on installer. Restart NVDA when prompted.

Press **NVDA+Alt+C** to open the chess board.

## Board interaction

The board uses an 8×8 grid of labeled square buttons and Lichess Blind Mode's core keyboard conventions. Arrow keys navigate spatially; **Space** selects and moves pieces on the offline board; **O**, **C**, **L**, **M**, and **F** announce the square, last capture, last move, legal moves, and board orientation. Use **I** for square/piece/rank/file commands. See [docs/keyboard_commands.md](docs/keyboard_commands.md) for the full command reference.

PGN review remains read-only and supports previous/next move navigation. Local engine analysis is available for offline positions and completed-game review. Connect from the **Lichess online play** panel to authenticate in your browser, challenge players, resume standard games, submit moves, read clocks, and use game actions. Online state follows Lichess server streams; an active game disables engine recommendations through controller and service policy. Completed games can be imported by game ID for offline review or saved as PGN. PGN parsing errors leave the current position unchanged.

## Development

Requires Python 3.11 or newer for development. `python-chess` 1.11.2 is bundled with its license because NVDA does not install Python package dependencies when an add-on is installed. The library itself supports Python 3.8 and newer.

```powershell
python -m pip install pytest ruff scons markdown
python -m pytest
python -m ruff check .
scons
```

The NVDA dialog itself requires a running NVDA instance and is not verified by the normal Python unit tests. The test suite validates the chess core, engine service with mocked UCI engines, controller fair-play policy and mocked Lichess HTTP/stream clients independently. Real account authorization, Credential Manager behavior, online play, clocks and screen-reader speech still require manual NVDA acceptance.

## Scope

Broadcast discovery/spectating, matchmaking, puzzles and MCP are not implemented. Online play currently supports standard chess and direct challenges. See [docs/roadmap.md](docs/roadmap.md) and the [engine integration guide](docs/engine_integration.md).
