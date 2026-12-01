# Board intelligence and accessible chess coaching — research notes

**Status: Deferred exploration — not planned.**

We will explore these ideas later. This document records preliminary research for future reference only. It is not an approved feature specification, implementation plan, roadmap commitment, dependency decision, or release target. No implementation work is requested at this time.

## Motivation

Help blind and screen-reader users understand relationships, strengths, weaknesses, threats, and opportunities in a chess position without reconstructing every relationship mentally. The potential scope extends beyond conventional engine evaluations and fixed material values.

## Reference projects

| Project | Relevant capabilities | Approach |
| --- | --- | --- |
| [Board Sense](https://sunlabs.app/projects/boardsense/) | Square control, piece inspection, attackers and defenders, pins, hanging pieces, exchange assessment, move deltas | TypeScript and chess.js; no conventional chess search engine for core features |
| [Chess Analysis Studio](https://github.com/dev-arcturus/positional_chess) | Dynamic piece contribution, game-phase-aware evaluation, tactical motifs, SEE, Stockfish analysis | Rust/WASM static evaluator and Stockfish worker |
| [JANUS](https://github.com/Vedang-P/Janus-chess-engine) | Explainable individual piece valuation, mobility, pawn structure, king safety | Python, custom classical evaluator and search |
| [Stockfish Evaluation Guide](https://hxim.github.io/Stockfish-Evaluation-Guide/?p=nnue) | NNUE-derived per-square contribution | Neural evaluator removal-based estimates; older network architectures |
| [Chess Revision](https://chess-revision.com/) | Candidate destination evaluation, move quality and coaching | Product reference; implementation not independently audited |
| [Chessyi](https://www.chessyi.com/) | Piece activity, attack/defense visualization and positional heatmaps | Product reference; exact implementation not independently audited |

Useful Python references: [python-chess](https://github.com/niklasf/python-chess), [chess-detect](https://github.com/aslyamov/chess_detect), [chess-tactics](https://github.com/kmike/chess-tactics), [engine-assisted chess-tactics](https://github.com/antonryoung02/chess-tactics), and [Sisyphus](https://github.com/salmiyounes/Sisyphus). These are candidates for investigation, not approved dependencies. Verify maintenance, licensing, accuracy and compatibility before reuse.

## Candidate capabilities

- Board intelligence: square control, attacked squares, attackers, defenders, legal mobility, pins and piece inspection.
- Tactical intelligence: forks, skewers, discovered attacks, hanging pieces, overloaded defenders, static exchange evaluation (SEE), move impact and capture risk.
- Positional intelligence: nominal material value, piece-square bonuses, mobility, pawn structure, king safety, threats, imbalance and game-phase-aware relative piece contribution.
- Engine intelligence: Stockfish evaluation, MultiPV, candidate destinations, move-quality assessment, NNUE-derived contributions and bounded tactical verification.
- Accessible coaching: concise spoken explanations, optional detailed inspection, comparison of pieces, variation exploration and post-game review.

These are research topics, not requirements or an ordered backlog.

## Technical approaches to investigate

### Deterministic board inspection

Use board primitives such as python-chess attacks, attackers, pin detection and legal move generation. Distinguish geometric attacks from legal destinations and legal captures. A pinned piece can still geometrically attack squares.

### Additive classical evaluation

JANUS assigns each piece material plus piece-square, mobility, pawn structure and king-safety terms. This provides an explainable heuristic score rather than an objective exchange price.

Reference: [JANUS evaluation.py](https://github.com/Vedang-P/Janus-chess-engine/blob/main/engine/evaluation.py).

### Marginal static contribution

Chess Analysis Studio's Rust implementation evaluates the original board, removes each non-king piece in turn, and reevaluates the board using a classical evaluator. Normalize the difference to the piece owner's perspective:

    contribution(piece) = owner_sign * (E(board) - E(board_without_piece))

The evaluator includes material, piece-square tables, mobility, pawn structure, king safety, threats and imbalance, with middlegame/endgame tapering. Its owner-side component breakdown need not sum to the total marginal contribution, which includes wider board effects. Published performance claims require independent benchmarking.

References: [piece_value.rs](https://github.com/dev-arcturus/positional_chess/blob/main/engine-rs/src/piece_value.rs), [eval.rs](https://github.com/dev-arcturus/positional_chess/blob/main/engine-rs/src/eval.rs), [see.rs](https://github.com/dev-arcturus/positional_chess/blob/main/engine-rs/src/see.rs).

### Neural and search-based contributions

Stockfish's diagnostic eval output may expose NNUE-derived piece contributions depending on the version. It is not a standardized per-piece UCI API. Alternatively, compare bounded searches on original and hypothetical positions, subject to validity checks and search cost. Removal changes material, geometry and tactical interactions; artificial positions may be invalid. Do not remove kings or equate marginal evaluation with exchange value. Keep mate scores distinct from centipawns.

References: [Stockfish UCI documentation](https://official-stockfish.github.io/docs/stockfish-wiki/UCI-%26-Commands.html), [python-chess engine API](https://python-chess.readthedocs.io/en/stable/engine.html).

### Exchange assessment

SEE estimates local capture/recapture material consequences; it does not establish the full tactical outcome. Board Sense documents exchange-aware pressure detection, but its exact exchange algorithm was not independently verified in the preliminary research. Investigate pins, x-rays, king legality, promotions and en passant in any future implementation.

## Possible architectural direction (not a decision)

Consider separating fast deterministic board inspection, optional static positional estimates, local exchange assessment and deeper Stockfish searches. A structured piece assessment could keep nominal material, additive heuristic score, marginal contribution, tactical risk, and factual explanations separate. No numerical estimate should be presented as an objectively correct piece price.

Any future design should first inspect the then-current ChessBeacon workspace, source, command, engine and policy architecture. Reuse existing ownership boundaries instead of creating parallel workflows. Preserve authoritative game state, cancellation and stale-result fencing. Keep keyboard navigation responsive and speech concise; offer detail on demand. Enforce applicable online fair-play restrictions for engine and non-engine assistance alike, according to the activity and platform rules.

## Questions for later exploration

- Which information is genuinely useful to screen-reader users, and at what verbosity?
- Which features overlap existing ChessBeacon capabilities?
- Which metrics are accurate, explainable, stable and sufficiently fast?
- How should evaluation methods and their limitations be communicated?
- Can existing algorithms be reused under compatible licenses, or should they be independently implemented?
- How should tactical and positional estimates be validated on representative openings, middlegames, endgames and edge cases?
- Which activities permit each capability under applicable fair-play rules?

Future exploration should establish evidence and user needs before proposing scope, acceptance criteria, architecture changes or a schedule.

**Disposition:** Retain as research notes. We will revisit later; no implementation is currently planned.
