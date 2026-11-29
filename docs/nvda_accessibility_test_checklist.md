# NVDA accessibility acceptance checklist

Record one run per built add-on package. Use NVDA Speech Viewer and note its exact text; also note the focused control's name and role after each action. Speech Viewer records text submitted to NVDA speech. It does not independently prove audible playback.

## Run details

- Date/time: 2026-11-29 (local runtime session)
- Windows version: not recorded by the bridge
- NVDA version: 2026.3.1
- ChessBeacon package version and archive path: 0.1.0, `accessibleLichess-0.1.0.nvda-addon`
- Speech Viewer open during acceptance: yes
- Unexpected speech, focus changes, or add-on log errors: None in the exercised scenarios; NVDA health snapshot reported zero errors.

## Board interaction

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| Open board | NVDA+Alt+C | One board square receives focus and is announced once as a button; no “selected” suffix | `E4, empty`, button | Pass |
| Empty square | Right from e4 | Focus announces F4 empty once; no summary rewrite | `F4, empty`, button; Speech Viewer: `F 4, empty button` | Pass |
| Occupied square | Down twice from e4 | Focus announces E2 white pawn | `E2, white pawn`, button | Pass |
| Edge navigation | At a8 press Up | No focus change or stale announcement | | |
| Move selection | Space on e2 (Enter also checked) | Explicit pawn-origin message; button name says move origin, not selected | Speech Viewer: `Selected white pawn on e2. Choose a destination.`; focus `E2, white pawn, move origin`, button | Pass |
| Preserve origin | Move focus to e3 | Origin remains e2 while focus follows e3 | | |
| Invalid destination | Activate e5 from e2 | Error spoken once; board and e2 origin remain unchanged | Speech Viewer: `Illegal move from e2 to e5. Choose a legal destination or cancel selection.`; focus stays E5, button | Pass |
| Cancel selection | Return to e2 and press Space | Selection clears and cancellation is spoken once | | |
| Legal move | e2, Space, e4, Space | e2/e4 names update, summary updates once, move is spoken once | Speech Viewer: `White pawn moves from e2 to e4: e4.`; focus `E4, white pawn`, button | Pass |
| Capture | Play e4xd5 | Captured piece and SAN are announced correctly | | |
| Castling | Load a castling position and castle | King and rook squares update | | |
| En passant | Load an en-passant position and capture | Source, destination, and victim squares update | | |
| Promotion choices | Promote once each to queen, rook, bishop, knight | Choice dialog preserves board/origin if cancelled; each choice produces the selected piece | | |
| Check and result | Play check, checkmate, stalemate/draw positions | Move and status are accurate without a duplicate focus utterance | | |

## Lichess commands and traversal

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| Flip | F | Orientation announced once; same logical square remains focused | Focus stayed on `E4, white pawn`, button; Speech Viewer: `Board flipped. Black at bottom.` | Pass |
| Flipped arrows | Right after flip | Physical direction, coordinate, and displayed square agree | Focus changed from E4 to `D4, empty`, button | Pass |
| Flipped Tab order | Tab from D4 | Order follows the displayed board | Focus moved to `C4, empty`, button | Pass |
| Square query | O twice on same square | Same exact square description spoken twice | Two Speech Viewer lines: `e4, white pawn.` | Pass |
| Piece cycle | K/Q/R/B/N/P and Shift+letter | Matches on-screen orientation; Shift reverses | | |
| Rank and file | Shift+1 from e4 | File destination and focus agree; shifted digit survives Windows key translation | `A4, empty`, button | Pass |
| Other board commands | C, L, M, Shift+M, X, Shift+X, Alt+X | Captures, last move, legal moves and rays are correct | | |

## Text entry and PGN

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| Command field typing | I, type F, then replace with `e4` and Enter | Text is not captured by board shortcuts; Enter runs one command and returns to board | F remained in the field; `e4` played and focus returned to `E4, white pawn`, button | Pass |
| Modified key passthrough | Ctrl+unknown, Alt+unknown | Add-on does not consume unsupported gestures | | |
| PGN forward/back | Shift+D then Shift+A | Played and undone wording is directional | | |
| PGN boundaries | Shift+A at start; Shift+D at end | “Beginning of game.” / “End of game.” | | |
| Repeated PGN query | Navigate to a move, then last-move query twice | Identical query is spoken twice | | |
| One-move PGN | Open and traverse a one-move game | First/final boundary messages are correct | | |

## Lifecycle and focus ownership

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| Reopen | Close and reopen board | Initial board focus is announced once | | |
| Close | Escape | Dialog closes and focus returns to parent | | |
| Outside navigation | Navigate in another application | ChessBeacon shortcuts do not intercept keys | | |
| Add-on reload/disable | Reload or disable ChessBeacon | Dialog closes safely; no add-on errors | | |
| External board update | Apply a test update without a board action | Names/summary update with no focus theft | | |
