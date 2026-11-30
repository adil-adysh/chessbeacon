# ChessBeacon Unified Analysis Modes and Branch Exploration Design

## Intent

Give keyboard and screen-reader users an explicit way to review a real position, compare engine lines, and make hypothetical moves without changing the source game. The same workflow must work for completed PGNs and public spectator positions, while regular play continues to route moves through its owning session.

## Goals

- Model `VIEW`, `ANALYZE`, and `PLAY` as interaction modes, separate from source/game activity and engine authorization.
- Allow a live Play source to enter read-only View; allow Analyze only when the applicable policy permits it.
- Keep View read-only while supporting permitted evaluation, candidate announcements, and temporary engine-line browsing.
- Copy the viewed position into an isolated `AnalysisBranch` for user moves, undo/redo, engine exploration, and an in-memory variation tree.
- Add `line`/`nextline` and `lines` commands with bounded, real-engine, staged MultiPV searches and browsable concise results.
- Keep source PGN, spectator stream, and active game state unchanged; preserve the viewed source position when returning from a branch.
- Enforce the existing capability/account fair-play policy at each engine-search entry and result-delivery point.
- Integrate typed commands and speech with current keyboard/focus behavior; update the requested documentation and tests.
- Deliver the implementation as a reviewable PR without merging it.

## Non-goals

- No persistent studies, cloud engine, bundled/downloaded Stockfish, broadcast round browsing changes, new network move API, or new chess-rules implementation.
- No blanket engine analysis access during the user's active competitive play.
- No global keyboard interception or change to Lichess shortcut semantics outside ChessBeacon's current board focus boundary.
- No claim of real NVDA acceptance from Python tests or packaging alone.

## Constraints

- Keep `python-chess` authoritative for legality, SAN/UCI, board copies, and engine interfaces.
- Reuse the single serialized `EngineService` UCI process; do not start a process per line or branch.
- Keep blocking engine work off the NVDA UI thread. UI callbacks apply only current, authorized results through existing UI-thread mechanisms.
- Retain source activity (`GameContext`/session identity), interaction mode, and fair-play capability as independent state.
- Use typed command validation and preserve invalid text in the command field.
- Bounds: at most 4 root candidates, 8 explicit rank selectors, 20 requested plies, 4 retained candidate paths, and one active exploration job per shared engine service. Report invalid bounds; never silently truncate.
- Scores are represented White-oriented and tied to the exact position searched. Partial PVs are reported as partial.
- Follow repository tabs, type hints, Python 3.11 target, vendored dependency, and offline-first conventions.
- Current branch is clean `main` at `ca8652a8ab2a910d87bc6d388596645cfb40a845`; fetched `origin/main` is the same commit. No open PRs exist. Existing merged PRs include the base spectator, engine, and speech features.
- Reference python-chess's current engine API for MultiPV/analysis and the official Lichess Blind Mode tutorial as behavioral guidance only.

## Approaches

1. **One full feature PR in five reviewable stages (selected).** Establish mode and branch state, add staged search, add command grammar/execution, integrate UI/speech, then complete tests/docs. This meets the cross-layer acceptance scenario in one review; it requires careful isolation around the large existing NVDA adapter.
2. **Backend PR followed by UI/speech PR.** Reduces each review and lets branch/search services settle first, but the first PR does not deliver a usable accessible workflow and requires coordinating interfaces across PRs.
3. **View-mode line exploration first, Analyze-mode user branches later.** Delivers line comparison earlier with fewer mode changes, but defers the explicit unified mode model and the user-move workflow requested in the acceptance scenario.

The user selected approach 1. Keep the requested five stages as logical review boundaries in a single PR; do not merge it automatically.

## Resolved interaction decisions

- A currently active live game may switch between Play and read-only View while its game session, clocks, and server updates continue. Analyze is available only when fair-play policy permits it; active competitive account state denies engine use and hypothetical analysis.
- Entering Analyze while an engine PV is being inspected starts from the underlying source position. The PV display is a read-only preview and does not change the source cursor or branch root.
- Switching View → Analyze again at the same source position resumes the existing in-memory branch and cursor for that app session.

## Proposed architecture

### State separation

- Keep `GameContext` and source session identity as facts about the viewed or active game.
- Add a small interaction-mode model (`VIEW`, `ANALYZE`, `PLAY`) rather than using additional `AppMode` values to stand in for source activity or engine policy.
- View is read-only. It may request/browse engine output only when the source's capability guard allows it.
- Analyze is backed by an `AnalysisBranch`; every hypothetical move and engine-generated node changes only that branch.
- Play continues to use the existing source owner: an offline game session or authenticated `OnlineGameSession`. Move commands in Play must never be routed through the analysis branch. Engine recommendations remain independently governed by capability policy.
- In non-playable source contexts such as archived PGN or spectator, selecting Analyze opens a branch from the current viewed position. Returning to View restores its saved viewing snapshot and focus. Returning to Play remains available only when a writable game session exists.
- A live game's Play and View modes may be switched while the server session and clocks continue; Analyze remains unavailable when fair-play policy denies it. Offline freeform analysis and paused engine-practice sources use their existing eligibility policy.

### Analysis branch and tree

Add a reusable branch model in the engine/analysis domain. It captures source session identity, source position identity, root FEN, a copied `chess.Board`, hypothetical move history, cursor/revision, optional tree, and engine result associations. Branch identity and result currency depend on the exact branch position and authorization, not on every later spectator stream revision.

Tree nodes hold an ID, parent ID, SAN/UCI, FEN, ply depth, source (`user` or `engine`), optional evaluation, and the identity of the analyzed position. Engine rank is search metadata and is not stored as a permanent move attribute. Branch navigation, parent/root, undo/redo, and root restoration operate only on the copied board/tree. Re-entering Analyze for the same source position during the app session resumes that branch and cursor rather than discarding it.

The source-view adapter records a return snapshot (FEN, source position identity, cursor/focus metadata). Entering Analyze from a temporary PV inspection starts at the underlying source position, not the currently displayed PV ply. For live spectating, stream updates continue in the existing session, but do not invalidate the copied branch or its engine results. Returning to View restores the recorded source view; the live session retains its newest confirmed state independently for a later explicit live action.

### Engine exploration service

Add a bounded exploration layer that submits sequential analysis stages through the existing serialized `EngineService`. Its stage API accepts a branch/root position, rank path or root line count, requested total plies, `EngineOptions`, cancellation token/job identity, and an authorization/current-position callback. It returns immutable result records containing path, SAN/UCI continuation, final FEN, final-position score, depth/settings, completeness, elapsed/search metadata, and clear partial/error state.

For each explicit rank selector, request enough actual MultiPV candidates at the current position, clamp requested candidate count only to the specified maximum and advertised engine support, validate the selected returned move against legal moves, and push it on a temporary board. At the last explicit selector, obtain a fresh PV for the remaining plies; validate each move and do not search one move at a time. Any score attached to the final line must come from a search of that final position; an intermediate stage score must not be presented as final. If the PV is short, return a partial line with an explanation.

For `lines N(length)`, root MultiPV analysis returns up to N genuine candidate lines (or fewer if the engine provides fewer candidates); retain at most four paths. Each line uses the engine's root PV for its continuation, then searches that line's final FEN to obtain its final-position evaluation. Do not label the root score as the final score. Make any inability to reach requested PV length explicit. Searches use configured limits per stage and an overall deadline; cancellation stops the active UCI handle, prevents queued stages from starting, and suppresses stale or newly disallowed results.

The service owns at most one active exploration job per shared EngineService. The design must avoid racing regular automatic analysis or engine-opponent work: the shared service serializes requests and exploration owns cancellation/restart semantics without creating another process.

### Commands and browse workflow

Extend `BoardCommand` parsing with explicit commands: `view`, `analyze`, `play`, `line`/`nextline`, `lines`, `selectline N`, `readline`, `branch`, `parent`, `root`, branch `back`, `undo`, and `redo`. `back` is branch-only and must not alias the existing previous-history action; existing `prev`/`next` and `prev line`/`next line` meanings stay intact. Parse rank selectors and positive plies or `m` full-move lengths, validate selectors <= 8, total length <= 20 plies, and candidate/path count <= 4. Reject lengths shorter than selector count and malformed syntax with useful messages.

`line` uses the rank of a position at each stage (`2>1` means rank 2 at root, then rank 1 after applying that choice). The output is an immutable, selectable line result; browsing uses a temporary board and move cursor. `nextline` aliases `line`. `lines N(length)` produces a concise count summary, with a command to select a candidate and navigate its moves. Do not read all candidate lines automatically. Preserve command input on parsing, policy, or execution errors.

### UI and speech

Integrate through existing controller/coordinator and wx UI ownership boundaries. The command field remains a native text control; no new global key grabs. View/Analyze mode changes announce once. Analysis and line jobs run on workers, then results are marshalled to the UI thread and checked again for job identity, branch/source position, and capability before display or speech. A live update must not emit branch speech or replace branch board state. Focus and orientation remain stable during jobs and are restored when leaving the branch.

For a line request, announce selected ranks and requested length at start; on completion announce readiness, length, final score/depth, and whether partial, then offer move-by-move navigation. For multiple lines, speak a concise candidate count and first-move summary only. Provide an explicit whole-line speech command. Hypothetical moves are clearly labeled as analysis and never announced as game events.

### Fair play

Reuse `Capability.ENGINE_RECOMMENDATIONS`, source adapters, account-level active-game tracking, and worker rechecks. Apply the same authorization to `eval`, `best`, `line`, `nextline`, `lines`, automatic searches, PV continuation and analysis-branch searches. Mode switching never changes account state or grants capability. Spectator viewing remains available while engine use is prohibited. No spectator component may submit through the authenticated game API. Correct the engine guide's inconsistency: spectator analysis of another user's public game is allowed only with authoritative confirmation that all account competitive games have ended.

### Documentation and validation

Update `docs/architecture.md`, `docs/engine_integration.md`, `docs/keyboard_commands.md`, `docs/lichess_keyboard_compatibility.md`, `docs/ui_navigation.md`, and `docs/nvda_accessibility_test_checklist.md`; add `docs/analysis_modes.md` and `docs/branch_exploration_syntax.md`. Clearly label ChessBeacon command extensions separately from official Lichess behavior.

Add deterministic tests for mode/source transitions, branch/source isolation, live spectator advancement, command parsing/bounds, staged rank semantics and final evaluation position, short PVs, capability checks, cancellation/stale suppression, one active job, summary speech, and preservation of focus/cursor state. Run the requested test, Ruff, SCons, and package validator commands after implementation; attempt real Stockfish/NVDA checks only when those environments are available and report them separately.

## Acceptance outcome

From a PGN or spectator position, the user can request and compare genuine engine lines in View; enter Analyze and make legal hypothetical moves with undo/redo and tree navigation; browse each engine continuation move by move; then return to the exact source view without source mutation. The same flows are denied engine access whenever the authoritative account guard reports a competitive game in progress. Play moves continue to use only the active game session.

## Builder calls

- Use the branch's source-position identity for exact restoration; live session updates remain independent, and returning to View does not silently jump to the newest stream position.
- When opening Analyze from PV inspection, use the underlying source position as the root; preserve branch history across View/Analyze switches for the same source position.
- For `lines`, obtain a final-position evaluation for each candidate continuation; the shared root MultiPV score describes only the root position.
- When returning to Play from a historical online view, require an explicit return to the latest confirmed position before move submission; do not submit from a stale historical cursor.
- A line's final evaluation comes from an explicit final-position search, even though its continuation comes from a fresh PV search. This avoids mislabeling an intermediate score.
- When an engine lacks MultiPV or returns fewer lines, return only genuine output and state the actual number available.
- Keep the feature in one PR but preserve the five requested review stages; leave commit granularity to the implementation plan and do not publish/merge the PR before review.
