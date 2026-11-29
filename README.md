# Accessible Lichess for NVDA

Accessible Lichess is a keyboard-first NVDA add-on foundation for offline chess and PGN review. M0 provides board navigation, piece inspection, legal-move listing, FEN output, PGN navigation and a small public Lichess user lookup client. Core chess features do not require a network connection or account.

## Install

Build `accessibleLichess-0.1.0.nvda-addon` as described below, then open the file in Windows and approve NVDA's add-on installer. Restart NVDA when prompted.

Press **NVDA+Alt+C** to open the chess board.

## Board interaction

The board uses an 8×8 grid of labeled square buttons and Lichess Blind Mode's core keyboard conventions. Arrow keys navigate spatially; **Space** selects and moves pieces on the offline board; **O**, **C**, **L**, **M**, and **F** announce the square, last capture, last move, legal moves, and board orientation. Use **I** for square/piece/rank/file commands. See [docs/keyboard_commands.md](docs/keyboard_commands.md) for the full command reference.

PGN review remains read-only and supports previous/next move navigation. Online play, clocks and engine evaluation are not implemented. PGN parsing errors leave the current position unchanged.

## Development

Requires Python 3.11 or newer for development. `python-chess` 1.11.2 is bundled with its license because NVDA does not install Python package dependencies when an add-on is installed. The library itself supports Python 3.8 and newer.

```powershell
python -m pip install pytest ruff scons markdown
python -m pytest
python -m ruff check .
scons
```

The NVDA dialog itself requires a running NVDA instance and is not verified by the normal Python unit tests. The test suite validates the chess core, controller, fair-play policy and mocked Lichess HTTP client independently.

## Scope

M0 does not implement online gameplay, broadcast consumption, OAuth, engine analysis, puzzles or MCP. See [docs/roadmap.md](docs/roadmap.md).
