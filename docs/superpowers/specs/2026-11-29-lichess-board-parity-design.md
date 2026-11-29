# Lichess Board Interaction Parity

## Intent

Make the offline board and PGN review in Accessible Lichess behave like Lichess Blind Mode (NVUI) for square focus, spatial navigation, board queries, and keyboard piece movement. The add-on remains an independent NVDA dialog and does not depend on the Lichess site.

## Live reference

On 2026-11-29, the Lichess analysis board was opened with Blind Mode enabled and NVDA. Its board exposes 64 buttons whose accessible names contain the square and piece (or empty-square marker). In NVDA focus mode, arrow keys move to adjacent board squares and the coordinate and piece remain in the accessible name. The official Blind Mode Tutorial and Changelog describe the board commands and announce formats. The on-page shortcut list was also visible on the analysis board.

References:

- https://lichess.org/page/blind-mode-tutorial
- https://lichess.org/page/blind-mode-changelog

## Interaction model

- Replace the single 64-item list box with an 8 by 8 grid of native, focusable wx buttons.
- Each button name is the square coordinate followed by its piece name, or “empty”. Keep the selected square in the controller, reflect selection and orientation in the grid, and return focus to that square after an action.
- Open with focus at e4, matching Lichess's documented board command default. Arrow keys move one square in the displayed board direction and stop at edges.
- Space selects a piece; Space on a legal destination makes the move. Selecting another friendly piece changes the origin. Illegal destinations leave the position unchanged and produce a short explanation. Local board moves are available in Offline Board mode; PGN review remains read-only.
- Announcements use the existing NVDA speech pipeline and concise Lichess-like phrasing. Repeating a query can be forced to speak again so a repeated last-move or square request is usable.

## Keyboard commands

| Command | Behavior |
| --- | --- |
| Arrow keys | Move square focus spatially |
| Space | Select a piece or make a legal local move |
| `o` | Announce current square and piece |
| `c` | Announce the piece captured on the last move, if any |
| `l` | Announce the last move |
| `m` / `Shift+m` | Announce legal moves / legal captures from the current square |
| `f` | Flip board orientation |
| `k q r b n p` | Cycle focus through matching pieces; uppercase searches backward |
| `1`–`8` / `Shift+1`–`Shift+8` | Focus a rank / file |
| `Shift+a` / `Shift+d` | Previous / next PGN move |
| `x` / `Alt+x` | Read diagonal / orthogonal rays from the current square; Shift reverses direction |
| `i` | Focus the command input |
| `Ctrl+o` | Load a PGN |
| `Ctrl+f` | Announce FEN |
| `Page Up` / `Page Down` | Retain as aliases for previous / next PGN move |
| `Escape` | Close the dialog |

The command input supports `b e4` or `board e4` to focus a square, `p N` (piece/color prefixes) to list piece locations, `s 1` to read a rank, `s a` to read a file, and `help`. Enter executes; Escape returns focus to the current board square. Engine, best-move, evaluation, clock, and network commands are unavailable and are not advertised.

## Boundaries

- Local piece movement is allowed only in Offline Board mode. PGN review does not mutate the recorded game.
- This change does not implement online play, engine analysis, clocks, puzzle mode, or additional Lichess services.
- Keep the chess controller independent of NVDA and wx. Keep command parsing independently testable.
- The package layout and Windows CI pipeline remain unchanged.

## Acceptance

- NVDA sees a labeled, focusable 8×8 board and arrow navigation changes both focused square and its accessible name.
- Starting position square speech, empty squares, orientation changes, movement boundaries, piece cycling, ranks/files, move/capture queries, rays, local moves, and PGN review commands follow the table above.
- PGN review remains unchanged by board-selection and offline move commands.
- Automated tests cover the controller and command parser without importing NVDA or wx.
- Build and package validation pass; live NVDA checks confirm the labeled focusable UI and command handlers. The available speech journal did not capture NVDA speech events, so audible synthesis could not be independently verified.

