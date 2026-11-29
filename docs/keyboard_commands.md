# Keyboard commands

## Open and navigate the board

Press **NVDA+Alt+C** in any application. The dialog opens with focus on e4. It exposes the chessboard as an 8×8 grid of labeled square buttons. Commands are captured only while the dialog is active.

| Key | Action |
| --- | --- |
| Arrow keys | Move focus to the adjacent square in the displayed board direction. Movement stops at board edges. |
| Space / Enter | Select a piece, then select a legal destination to make a local move. Select another movable piece to change the origin; activate the origin again to cancel. Choose a promotion piece when prompted. |
| O | Announce the focused square and its piece, or that it is empty. This repeats on every press. |
| C | Announce the piece captured on the last move. |
| L | Announce the last move. |
| M / Shift+M | Announce legal moves / legal captures from the focused square. |
| F | Flip board orientation. Focus stays on the same logical square; visual and Tab order follow the new orientation. |
| K, Q, R, B, N, P | Move focus to the next matching piece; repeat to cycle. Uppercase with Shift searches backward. |
| 1–8 | Move focus to that rank, keeping the current file. |
| Shift+1–Shift+8 | Move focus to files a–h, keeping the current rank. |
| Shift+A / Shift+D | Go to the previous / next PGN move. |
| Page Up / Page Down | Aliases for previous / next PGN move. |
| X / Alt+X | Read diagonal / rank-and-file rays from the focused square. Add Shift to scan in reverse order; repeat to continue around the board. |
| I | Focus the command input. |
| Ctrl+O | Load a PGN file. |
| Ctrl+F | Announce the current FEN. |
| Escape | Close the dialog, or return from command input to the board. |

Local moves are enabled on the offline board. A loaded PGN is read-only; move-history navigation does not alter it. The focused square's accessible name includes its coordinate and piece (or “empty”). Focus does not mark a chess piece as selected. Only the active move origin is identified as “move origin.”

## Command input

Press **I**, type one command, then press Enter. Escape returns to the selected board square.

| Command | Action |
| --- | --- |
| `b e4` or `board e4` | Focus square e4. |
| `p N` / `p n` | List white knights / black knights. Use any piece letter `KQRBNP`; uppercase means white, lowercase means black. |
| `p A` / `p a` | List all white / black pieces. |
| `s 1` | Read rank 1. |
| `s a` | Read file a. |
| `e4`, `Nf3` | Play a legal SAN move on the offline board. |
| `e2e4`, `a7a8n` | Play a legal UCI move; promotion suffixes `q`, `r`, `b`, or `n` are supported. |
| `help` | Read the supported command forms. |

Online play, engine moves, evaluation, clocks, puzzles and network commands are not implemented. See [the Lichess Blind Mode tutorial](https://lichess.org/page/blind-mode-tutorial) for the reference interaction model.
