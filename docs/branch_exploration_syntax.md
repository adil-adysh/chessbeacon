# Branch exploration commands

These are ChessBeacon-specific commands, not Lichess website shortcuts or server-analysis commands. Enter them in the board command field after focusing a square and pressing **I**.

| Command | Meaning |
| --- | --- |
| `line 1(4)` | At the current View source or Analyze-branch position, follow rank 1 for four plies, searching again at each explicit rank step. |
| `line 2>1(4)` | Select rank 2 at the current position, then rank 1 at the resulting position; search a continuation for the remaining plies. |
| `line 2>1>2(6)` | Re-search each selector at its own current position, then continue for six total plies. |
| `line 1(4m)` | Request four full moves (eight plies). |
| `lines 4(8)` | Retain up to four engine-returned root candidates, each with an eight-ply PV. |
| `nextline 2>1(4)` | Alias for a staged `line` request. |
| `selectline 2` | Select engine rank 2 from the latest result. |
| `readline` | Read the selected line in full on request. |
| `prev line`, `next line` | Step backward or forward through the selected temporary line. |
| `insertline` | In Analyze mode, explicitly insert the selected line into the persistent branch at the position where it was explored. |

Spaces around selectors and parentheses are accepted. Ranks are integers 1–4 separated by `>`.

## Bounds and result semantics

- A rank path has 1–8 selectors, and requested length cannot be shorter than the selector count.
- A request is 1–20 plies. The `m` suffix doubles full moves into plies; values above 20 are rejected.
- `lines` accepts 1–4 candidates. An engine that returns fewer candidates reports the actual available count and a partial result; ChessBeacon does not invent or substitute a move.
- Every returned UCI move is checked for legality and SAN consistency with bundled python-chess. Illegal or malformed engine PVs are rejected.
- `line` ranks are selected from a fresh MultiPV search at the position reached by the previous selector. The continuation is searched from that resulting position.
- Every completed candidate receives a separate search at its exact final FEN. Scores use the engine's White-oriented centipawn or mate score; the root candidate score is not reused as the final-position score.
- A short PV is returned as partial with its actual final FEN. Engine depth, requested settings and elapsed time are carried with the line result.
- Exploration uses one shared engine service, at most one active job, a 10-second default budget per stage and a 60-second default overall budget. Depth-limited searches are stopped at these deadlines too.
- Capability and source-position checks run before each stage and before delivery. `stop`, switching modes, changing the analysis branch or closing the workspace cancels pending work.

The temporary line viewer and persistent analysis tree have separate cursors. In View, candidate browsing never changes a branch or source history. In Analyze, browsing still leaves the branch unchanged; `insertline` copies the selected line only after validating every move. Existing equivalent child moves are reused and sibling variations are preserved. None of these operations submits a move to Lichess. For modes and fair-play rules, see [analysis modes](analysis_modes.md) and [engine integration](engine_integration.md).
