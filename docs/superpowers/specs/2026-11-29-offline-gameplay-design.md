# ChessBeacon Offline Gameplay Design

## Intent

Turn ChessBeacon's existing offline board, read-only PGN review, and local UCI analysis into a complete keyboard-first offline chess application. A user can play either side against a local UCI engine or play both sides locally, optionally use a clock, finish or resign a game, save it, resume an unfinished local game, and review saved games without changing the active game. No network access is required.

## Goals

- Provide a shared, typed session contract that offline and future online session implementations can implement.
- Keep this branch's implementation strictly offline. It must not add authentication, network gameplay, or modify online modules.
- Support standard chess, legal moves, four promotions, castling, en passant, checkmate, automatic draws, resignation, pause/resume, restart, and undo.
- Surface valid claimable draws as explicit actions; never turn threefold repetition or the fifty-move rule into an automatic draw.
- Let users choose engine opponent or local human, White/Black/random, engine executable and supported strength controls, and optional initial time plus increment.
- Run UCI work away from NVDA's UI thread; cancel on every lifecycle change and reject stale results by session, request, and position revision.
- Save and load PGN, resume eligible unfinished games, open multi-game PGN collections, and review using a cursor separate from the active session.
- Preserve keyboard navigation, accessible labels, focus, concise speech, and braille-compatible information.
- Keep analysis distinct from engine-opponent move selection and preserve the fair-play policy for competitive human sessions.

## Non-goals

- Lichess OAuth, online gameplay, broadcast, or edits to an online implementation.
- Chess variants, arbitrary starting positions, bundled/downloaded engines, engine assistance in competitive human games, or redesign of existing board navigation.
- A generic networking, persistence, or event framework beyond the shared session contract needed by these modes.

## Constraints and current code

- `python-chess` in `vendor/chess` remains the sole authority for chess legality, outcome, SAN/UCI, FEN, and PGN.
- `ChessController` currently owns the interactive board and focus/navigation state. It supports local legal moves, but not game ownership, turns/roles, lifecycle, or undo. `PGNReview` is read-only and navigates a single mainline.
- `EngineService` owns one asynchronous UCI process for analysis. Its analysis API is not the engine-opponent API; the engine must not block NVDA callbacks.
- `EngineAnalysisController` currently depends on `ChessController` and `ENGINE_RECOMMENDATIONS`. Keep that capability denied for active competitive games; engine-opponent requests are a separate, explicitly allowed operation.
- Keep NVDA/wx access in `nvda_integration.py`; core session, clock, persistence, and UCI behavior remain testable under regular Python.
- Do not expose engine recommendations during active local-human-vs-human games; completed-game review remains permitted.
- Use a dedicated `feature/offline-gameplay` worktree/branch from `origin/main`. PR #3 (local Stockfish analysis) is merged. No open PRs are present. Uncommitted engine-presentation test edits in the original checkout/worktree remain out of this branch.
- Saved games are user files outside the add-on installation directory. A saved in-progress game restores paused; time does not elapse while ChessBeacon is closed.
- Real NVDA behavior, focus, speech, and key interception require manual validation. Tests/builds alone cannot establish accessibility acceptance.

## Approaches considered

1. **Add lifecycle to `ChessController`.** Lowest initial integration cost, but it would mix UI navigation with player roles, clocks, results, persistence, and engine lifecycle.
2. **Use a shared session protocol and implement an offline session.** Adds a small contract and adapter boundary, keeps offline ownership and tests clear, and gives future online work a stable shape without implementing network behavior here. **Selected.**
3. **Build a broad online/offline framework now.** It would require speculative network rules and coordination with an online implementation that is not currently visible in this repository, increasing scope and risk.

## Selected design

### Session contract

Add small session value models and a `GameSession` protocol under `accessible_lichess/sessions/`. The contract exposes immutable snapshots and the following concepts: session ID and type; position FEN and monotonic position revision; immutable move history; player roles and side to move; game status and result; available actions/capabilities; subscription/unsubscription to semantic events; move requests; and close.

`request_move(uci, expected_revision) -> request_id` is request-oriented. An offline session may accept or reject synchronously, while a future online session may wait for server confirmation. Only an accepted move advances the authoritative snapshot/revision. Events distinguish accepted and rejected requests, position/turn changes, game completion, clock changes, and closure. Events and snapshots carry session identity/revision so consumers discard stale deliveries. Snapshots never expose mutable `chess.Board` objects.

The offline session owns its authoritative `BoardState`, player roles, history, result, clock, and lifecycle. `ChessController` remains responsible for focused square, orientation, move-origin selection, and board navigation; it submits moves through the active session and renders snapshots. Automatic orientation changes by side-to-move are an optional setting and default off to preserve the existing manual orientation behavior. The engine analysis controller is adapted to consume a narrow position/capability source that can be backed by a session, while engine-opponent moves use a separate operation and policy path.

### Offline play and lifecycle

Create games from the standard position with either two local humans or one local human plus one configured UCI engine. Random color uses an injectable chooser for deterministic tests. Engine strength is configured only when advertised options exist (`UCI_LimitStrength`, `UCI_Elo`, `Skill Level`); unsupported options fall back to a bounded search limit and the UI reports the effective setting.

The engine receives a copied board and a request tagged with session ID, request ID, and position revision. Its result is checked for session identity, active status, current revision, engine-to-move role, and legal move before applying through the session. New game, pause, resignation, undo, timeout, restart, and close cancel pending searches. Rejected or stale responses cannot change state.

The engine-opponent and analysis operations share serialized UCI process ownership and never overlap. A computer game may be paused and analyzed as offline practice; it stays paused when analysis finishes. An active local-human game does not expose engine analysis. If an engine opponent fails to start or return a legal move, leave the board/history unchanged, pause and freeze the game clock, announce the failure once, and expose Retry; never infer resignation or a game result from a local engine error. A retry starts a new tagged request and resumes the game only after a legal response is accepted.

Represent active, paused, resigned, and completed status independently of board legality. Use `Board.outcome(claim_draw=False)` (or matching python-chess APIs) for automatic outcomes; threefold and fifty-move claims remain available actions and do not silently end the game. A draw claim checks `can_claim_draw()` and records a draw only after a valid explicit claim. No move is accepted after a terminal result. Resignation records the opposing side as winner. Starting a replacement game or loading over an unsaved game presents Save, Discard, and Cancel choices.

Undo removes one ply for local-human games and the latest complete human/engine pair in engine games when available. It is disabled after a terminal result unless a new/restart action is chosen. It cancels engine work and restores the corresponding saved clock snapshot before play resumes.

### Clocks

Use an injectable monotonic source. A clock stores each side's remaining time and increment; elapsed time is charged only to the active side. Pause freezes exact remaining values; resume restarts the active side. A single session-owned deadline/wakeup mechanism checks flag fall; do not create a timer thread for every move. The UI may refresh a clock display on one bounded timer without changing focus or speaking every second. Configurable short warnings are emitted once per threshold and never interrupt navigation. Save/load stores remaining time and restores the game paused.

### PGN save, load, resume, and review

Build PGN from the session's initial position, move stack, player names, result, termination, and supported clock metadata. Load files using validated python-chess PGN parsing into temporary values before replacing anything. File parsing and writing run on workers; UI completion is marshaled back through wx. Multi-game files are presented as a game list; malformed entries are reported and cannot damage the active session. An unfinished local game is resumable only when its result is `*`, its position is valid, and it has no unsupported online/session metadata; restore it paused.

Review uses a separate `PGNReview`/cursor and a copied board. It never seeks or mutates the active session. Review can reach the initial and final positions and return focus to the current game position. Preserve the current game's review cursor when returning.

### NVDA interaction

Keep the board as the primary surface and add a separate, logically grouped Game controls/New Game workflow instead of expanding the engine-analysis group into a large settings dialog. Controls cover new game setup, start, pause/resume, undo, resign, restart, save, load/review, return to game, last move, clock, and status. Preserve existing gestures and don't claim global shortcuts from text controls; add actions through named accessible buttons/dialog controls and documented non-conflicting gestures only where needed. Engine moves update the board once and produce one concise move announcement without moving focus. Turn changes in local-human mode are concise; clock ticks and routine board navigation remain silent.

### Documentation and validation

Update architecture, README, keyboard commands, and engine integration notes where responsibilities or controls change. Add deterministic unit tests for the session protocol/offline implementation, lifecycle, special moves, draw semantics, engine request cancellation/staleness, clocks, persistence/resume, review independence, and shutdown. Use fake clocks and mocked UCI processes. Run targeted tests during implementation, then the full pytest suite, Ruff, SCons, and package validation. Report real-engine results separately from mocked-engine results and list unverified NVDA manual checks.

## Builder decisions

- Keep the common protocol narrow and request/event-oriented; do not implement any online session or transport in this branch.
- Preserve `ChessController`'s focus/orientation responsibility and route game moves through a session rather than putting lifecycle into wx handlers.
- Restore saved clocks paused; offline clock time does not run while the app is closed.
- Undo one move in local-human mode and a complete two-ply turn in engine mode when available.
- Use separate New Game/Game controls and the existing analysis controls; retain current board gestures.
- Treat the user-specified acceptance list as in scope. If the online agent's actual contract becomes available before implementation, reconcile the protocol before adding downstream assumptions.
- Event listeners may be called from the thread that made the state change; listeners must stay fast and UI adapters marshal UI work with `wx.CallAfter`.
- Automatic orientation follows side to move only when the user enables it; the default remains manual orientation.
- Engine analysis may be requested during a paused engine-opponent practice game, but not during an active local-human game; the UCI process serializes analysis and opponent searches.
- Engine startup/search failure pauses the session and freezes its clock; retry is explicit and no result is assigned.
