# ChessBeacon Architecture Inventory

## Follow-up audit — 2026-12-01, based on `370ecacc71c630d7061d1846cc4e12272a220dbb`

This follow-up supersedes the earlier checkout/PR baseline below for the hardening work in this branch. `origin/main` was fetched and matched the specified commit. The audit branch is `codex/post-merge-architecture-hardening`; the starting worktree was clean, active worktrees were inspected, and no open GitHub PRs were returned. Baseline on that commit: 697 pytest tests passed, Ruff passed, application Pyright reported 0 issues, the architecture checker passed against `origin/main`, SCons built the add-on, and package validation passed. The earlier audit entries remain as historical records.

### Verified findings and outcome

| Finding | Severity | Evidence and caller | State owner | Existing/new regression evidence | Expected behavior and current outcome |
| --- | --- | --- | --- | --- | --- |
| F1: production workspace bypassed the source adapter ports | Medium, architectural | Before this change, `ChessDialog` supplied controller snapshot/fallback callbacks to `BoardWorkspaceSession`; the adapter classes were only tested independently. Source navigation came from controller-specific code or `SpectatorCursor`. | `OfflineGameSession`, shared `PGNReview`, `OnlineGameSession`, and `SpectatorCursor` remain authoritative; adapters now supply workspace position/history/move ports. | `test_workspace_navigates_pgn_through_source_adapter_and_publishes_its_position`, `test_workspace_source_replacement_leaves_analyze_and_uses_new_adapter_snapshot`, adapter identity/move tests, and spectator/broadcast source tests. | **Resolved in composition.** PGN, offline and online adapters are bound by `ChessDialog`; spectator and official broadcast adapters are bound lazily after their cursor has a confirmed position. Workspace snapshots read the adapter reference and real moves delegate through the adapter to the session owner. |
| F2: common branch/exploration analysis orchestration duplicated in both wx dialogs | High, policy/result lifecycle | Both dialogs previously registered tickets, buffered callbacks before search IDs, stopped jobs, checked ticket/source/policy identity and delegated exploration using parallel implementations. | `AnalysisJobManager` owns shared job identity; `EngineService` owns engine scheduling/process; `EngineExplorationService` owns staged exploration; new `AnalysisOrchestrator` owns common workspace request lifecycle. Source/mode policy queries and presentation remain in each dialog. | `test_analysis_orchestrator.py` covers callback buffering, cancel/late callback rejection, source/policy-bound acceptance and routing to the existing exploration service. Existing analysis-job, engine-controller and exploration suites cover cross-workspace conflicts and staged cleanup. | **Common lifecycle extracted.** Both dialogs use the wx-free orchestrator for direct branch search start/cancel/result acceptance and exploration dispatch/job identity validation. `wx.CallAfter` remains at the UI boundary; policy authority and schedulers were not duplicated. |
| F3: source-history navigation leaves Analyze before boundary success is known | Low, documented behavior | `BoardWorkspaceSession.dispatch()` changes to View before `_navigate_source()`; this behavior was already named by `test_source_navigation_leaves_analyze_mode_before_running_source_callback`. | `BoardWorkspaceSession` owns mode/navigation dispatch; each source adapter owns its cursor bounds. | New `test_source_history_boundary_failure_still_leaves_analyze_for_view` covers first/last PGN boundaries. Adapter suites cover spectator and online cursor limits and read-only historical move rejection. | **Contract retained and clarified.** A failed first/last navigation reports its boundary and leaves the workspace in View. Native speech/focus timing remains unverified. |
| F4: live updates may invalidate a pinned position or engine preview | Medium, user-visible state retention | Trace confirmed `SpectatorCursor.update_live()` notifies source listeners for every snapshot but only notifies viewed-position listeners when the viewed position changes. `_on_view_position_changed()` clears origin-bound engine preview; pinned updates do not call it. | `SpectatorSession` owns confirmed live state; `SpectatorCursor` owns viewed history/follow mode; `EngineLineViewer` owns temporary preview; `AnalysisBranch` owns hypothetical branch. | New tests cover followed-live notification, pinned source stability, Return to Live, and independent branch stability; existing tests cover pinned cursor and temporary variation source tracking. | **No product fix was needed.** Pinned live updates do not move the view or branch; a followed-live position change and explicit cursor navigation notify consumers and invalidate origin-bound preview. Focus and speech behavior still requires NVDA acceptance. |
| F5: native NVDA acceptance for unified modes and updated adapter flows | High, accessibility acceptance | Headless pytest and package checks cannot establish native speech, focus, accessible names or key interception. Current checklist records these scenarios as Not run. | NVDA/wx presentation adapters and dialogs own native accessibility behavior. | `docs/nvda_accessibility_test_checklist.md`, section “Unified modes and branch exploration — current implementation”, including the added post-merge cases. | **Outstanding.** No running NVDA installation was available for this pass. The checklist names the exact manual cases still required. |

Exact current entry points and callers:

| Finding | File and line range | Caller / path |
| --- | --- | --- |
| F1 | `application/board_workspace.py:141-207`; `ui/workspace_dialog.py:440-497`; `ui/spectator_dialogs.py:1110-1123` | `ChessDialog` and `WatchGameDialog` bind source ports; board history commands reach `BoardWorkspaceSession._navigate_source()`. |
| F2 | `application/analysis_orchestrator.py:20-220`; `ui/workspace_dialog.py:1347-1660`; `ui/spectator_dialogs.py:1531-1844` | Both wx dialogs capture source/mode/policy state, delegate request lifecycle, then marshal result callbacks through `wx.CallAfter`. |
| F3 | `application/board_workspace.py:67-90,178-207`; `docs/analysis_modes.md` | `BoardWorkspaceSession.dispatch()` switches to View before invoking its history navigator. |
| F4 | `sessions/spectator.py:155-174,333-341`; `ui/spectator_dialogs.py:1285-1306` | The stream timer applies snapshots; `SpectatorCursor` notifies the view listener only when the selected position changes. |
| F5 | `docs/nvda_accessibility_test_checklist.md:176-180` | Manual NVDA installation and a human operator are required to validate native speech, focus, accessible names and keyboard routing. |

### Dependency and state ownership after the change

Before, source selection and parts of search identity were composed separately inside each wx dialog:

```mermaid
flowchart LR
  UI[Workspace and spectator wx dialogs] --> CTRL[Controller or spectator cursor]
  UI --> ADAPTERS[Position adapters, mostly isolated]
  UI --> JOBS[AnalysisJobManager]
  UI --> ENGINE[EngineService and EngineExplorationService]
```

After, source and analysis application contracts have production callers while wx remains responsible for rendering and thread marshalling:

```mermaid
flowchart LR
  UI[Workspace and spectator wx dialogs] --> WS[BoardWorkspaceSession]
  WS --> PORTS[PositionReader / HistoryNavigator / MoveSubmitter]
  PORTS --> OWNERS[PGN, offline, online and spectator owners]
  UI --> ORCH[AnalysisOrchestrator]
  ORCH --> JOBS[AnalysisJobManager]
  ORCH --> ENGINE[EngineService / EngineExplorationService]
  UI -->|wx.CallAfter| UI
```

| State | Owner after hardening | UI/application relationship |
| --- | --- | --- |
| Confirmed offline and online games | Their owning game sessions | Adapters read snapshots and delegate validated real moves. |
| PGN review cursor | Shared `PGNReview` in the main dialog | `PGNReviewPositionSource` exposes the same cursor used by the controller, avoiding a second production cursor. |
| Spectator live snapshot and viewed cursor | `SpectatorSession` and `SpectatorCursor` | Arena/broadcast adapters expose current viewed reference and history operations; live state remains independently authoritative. |
| Workspace source/display references and mode commands | `BoardWorkspaceSession` | Immutable snapshots combine source reference with source, branch or preview display position. |
| Search/job identity | `AnalysisJobManager` and `AnalysisOrchestrator` | The orchestrator owns each dialog's direct search ticket/search ID and delegates cancellation/acceptance; manager remains cross-workspace authority. |
| UCI process and staged MultiPV exploration | `EngineService` and `EngineExplorationService` | Existing services retain scheduling, cleanup and resource ownership. |
| Policy/account activity | `PolicyService` | Dialogs inject current authorization decisions; no policy state moved into the orchestrator. |
| Branch and temporary engine line | `AnalysisWorkspace` / `AnalysisBranch` and `EngineLineViewer` | Live updates do not mutate a copied branch; a preview is tied to its captured source origin. |

### Verification and remaining acceptance

On this branch, `python -m pytest -q` passed (**714 passed**); `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` passed; `python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application` reported 0 errors, warnings or information; `python scripts/check_architecture.py --base-ref origin/main` passed; `scons` built `accessibleLichess-0.1.0.nvda-addon`; `python scripts/validate_addon_package.py` validated that archive; and `git diff --check` passed. Native NVDA checks still required: open/reopen and mode focus/speech; both board orientations; PGN and spectator history boundaries; followed/pinned live updates while a branch or PV is visible; online historical move rejection and command confirmation; keyboard-field key interception; cancellation and unload cleanup. No live authenticated gameplay was used.

## Scope and baseline

Inspected the current open PR #10 head, `f5606ee5dbf81834629bc1480b1be0c47d65df88`, on 2026-11-30. PR #10 is open and its latest GitHub build check passes. The audit fixes from PR #1 are already merged into `main` and are ancestors of this head; there is no separate audit change set to replay. The repository checkout supplied with the task remains clean and unchanged; refactoring work is isolated on `codex/production-architecture-refactor`.

Baseline commands on the PR head:

- `python -m pytest`: **549 passed** (Python 3.13.17).
- `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`: **passed**.
- The CI workflow also runs `scons` and `python scripts/validate_addon_package.py`. `pyproject.toml` contains Pyright settings, but CI does not run a type-check command and `pyright` is not installed in this environment.
- No NVDA runtime test was performed for this baseline. The accessibility checklist records a partial earlier NVDA 2026.3.1 run; it does not validate the current PR head or any refactor changes.

## Dependency map

```mermaid
flowchart TD
    NVDA["nvda_integration.py\nplugin lifecycle, navigation, composition"] --> UI["accessible_lichess.ui\nworkspace/spectator dialogs\nmenu and NVDA adapters"]
NVDA --> APP["application\nBoardWorkspaceSession\ncommands, modes, snapshots"]
    NVDA --> CTRL["controller\ncommands, board state, offline coordinator"]
    NVDA --> SESS["sessions\noffline session, spectator cursor"]
    NVDA --> LICH["lichess\nclient, online session, streams"]
    NVDA --> ENG["engine\nbranch, preview, analysis, service"]
    CTRL --> CORE["chess_core\nBoardState, PGNReview"]
    CTRL --> POL["policies.capabilities"]
    SESS --> CORE
    SESS --> LICH
    LICH --> CORE
    LICH --> SESS
    ENG --> CORE
    ENG --> POL
    UI --> ENG
    UI --> POL
    UI --> SPEECH["presentation.speech"]
    NVDA --> INFRA["infrastructure.logging_diagnostics"]
    INFRA --> DIAG["application.diagnostics\nevent contract"]
    APP --> DIAG
    NVDA --> VIEW["presentation.board_view / announcements"]
APP --> ENG
```

This is still not a complete Clean Architecture boundary. The application package owns canonical commands, interaction modes, `AnalysisModeCoordinator`, `BoardWorkspaceSession`, immutable workspace contracts, source ports, job coordination and the diagnostic event contract; controller command/mode and UI mode paths remain compatibility re-exports. `nvda_integration.py` now provides plugin lifecycle, navigation, shared-service composition and compatibility re-exports; `ui.workspace_dialog` and `ui.spectator_dialogs` own the native workflows. Remaining known dependency debt includes application analysis orchestration using engine branch models, `engine.controller` naming concrete `EngineService`, `sessions.spectator` importing the Lichess stream snapshot type, and infrastructure/session modules referring to concrete session implementations. Phase 10 added automated checks for the agreed import boundaries; these checks do not imply that every known dependency has already been inverted.

## State ownership

| State | Current owner | Boundary or ambiguity |
| --- | --- | --- |
| Chess rules and board snapshots | Bundled `python-chess`; `BoardState` wraps board queries and move records | Preserved boundary; vendored code is untouched. |
| Offline game | `OfflineGameSession` | `OfflineGameController` mirrors snapshots into `ChessController`; the dialog also coordinates lifecycle and rendering. |
| Freeform board and PGN cursor | `ChessController`; PGN parsing/history in `PGNReview` | Controller owns both board navigation and source review state. |
| Lichess game | `OnlineGameSession` | Server-authoritative state and pending move IDs are separate from the controller's rendered board/history mirror. |
| Public spectator game | `SpectatorSession`; view/history cursor in `SpectatorCursor` | Good source/view split, but the cursor imports a concrete infrastructure snapshot. |
| Hypothetical analysis | `AnalysisWorkspace` owns registered `AnalysisBranch` trees; `AnalysisModeCoordinator` owns the active branch selection | Dialogs still hold active branch references and presentation state. |
| Shared board workflow | `BoardWorkspaceSession` owns common command decisions, workspace revision/events and close state for PGN/offline and spectator dialogs | Source sessions, branches, engine services and wx presentation remain separate owners behind injected callbacks. |
| Engine PV preview | `EngineLineViewer` owns temporary line selection/cursor on a copied board; `AnalysisModeCoordinator` composes it with `AnalysisWorkspace` | Dialogs still render the preview, and a small compatibility alias remains at the old navigator import path. |
| Focus and orientation | `ChessController` for the main workspace; `WatchGameDialog` fields for spectator | Similar state is held in different owners and restored by separate code paths. |
| Engine process and searches | Shared `EngineService`; application-level `AnalysisJobManager` owns request identity across ordinary, branch and staged exploration jobs | The manager invalidates result identity; each engine owner separately stops searches and releases staged resources. |
| Account competitive games | `ChessController` tracks active IDs; NVDA integration persists a protected marker | Defensive checks exist at controller, engine controller/service, and spectator source boundaries. |
| Application boundary snapshot | `application.workspace` carries immutable source and display references | It does not own sessions, branches or engine processes; it records one current displayed position and its view metadata. |
| Offline persistence | `offline.persistence` uses the existing PGN representation for save, collection review and resume | Format and ownership are preserved; analysis branches are not persisted. |
| User preferences and credentials | NVDA configuration map and the `Credentials`/Windows Credential Manager adapter | Existing storage formats and credential boundary are unchanged; native Windows credential acceptance remains unverified here. |
| Diagnostics | `application.diagnostics` defines optional structured events; infrastructure logging adapter emits approved metadata | Events are transient; no board position, move, account/game ID, token or raw exception message is logged. |

## Command and event flow

- Board gestures pass through `controller.keyboard.map_board_gesture`. Common semantic actions in both dialogs become canonical `BoardCommand`s and use their `BoardWorkspaceSession`; ordinary square/control actions remain wx event handlers.
- Typed input is parsed by canonical `application.commands.parse_board_command` (the `controller.commands` path re-exports it), then sent to each dialog's `_execute_command`. Both PGN/offline and spectator dialogs dispatch mode, hypothetical branch moves, branch navigation, staged-line commands, branch analysis and stop-analysis through the same session implementation. Source history/live navigation, clocks, opponent information, online move submission, real offline moves and ordinary candidate rendering remain source-specific adapter callbacks.
- Offline moves pass through `OfflineGameController` to `OfflineGameSession`; session events update the board controller through its injected dispatcher.
- Online moves are validated against the displayed controller board, submitted through `OnlineGameSession`, tagged with a request ID, and later reconciled against server snapshots.
- Spectator moves are never submitted. The UI timer applies confirmed stream snapshots to `SpectatorSession` and `SpectatorCursor`.
- PGN history navigation changes the review cursor, not the authoritative offline or online game.

## Asynchronous job lifecycle

- Engine searches use one `ThreadPoolExecutor(max_workers=1)` and one lazily owned UCI process in `EngineService`. Search IDs, bounded timeouts and execution-time fair-play authorization remain service responsibilities. `application.analysis_jobs.AnalysisJobManager` adds one bounded, shared identity contract across workspaces and ordinary, branch and staged-exploration jobs: job ID, request generation, workspace, source and source-position IDs, authorization context, policy revision, cancellation and completion state. The shared manager invalidates results immediately and notifies owners outside its lock; `EngineAnalysisController`, branch adapters and `EngineExplorationService` separately stop the owned engine search and staged resources. Dialog callbacks use `wx.CallAfter` and recheck ticket, source, policy and workspace before updating controls.
- Account and online-game NDJSON streams use separate worker threads and bounded queues. A UI timer consumes events and applies snapshots; workers do not update wx controls.
- Spectator streaming has a worker and bounded snapshot queue. The dialog timer applies confirmed snapshots and keeps a distinct review cursor.
- Offline UCI opponent moves are tagged by session/request/revision and accepted through the owning session. PGN parsing and file operations use background workers.
- Cancellation invalidates engine results independently from stopping/closing the shared process. The manager keeps a bounded 256-snapshot job history and adds no queued worker tasks; the existing serialized service and bounded exploration deadlines remain the resource limits.

## Authorization map

`policies.service.PolicyService` owns the shared account-game set, account relevance/freshness, policy revision and structured decisions with stable reason codes. It evaluates source context, explicit source capabilities, correspondence restrictions, writability and authorization freshness. `ChessController`, `OfflineGameController` and `SpectatorAnalysisPositionSource` use that authority; the authenticated stream marks policy stale on reconnect/failure and records game-start events immediately without touching wx/controller state. Protected startup IDs are restored as active and unconfirmed, and only an authoritative account refresh clears unknown state. `EngineService` keeps its execution-time authorization callback; `EngineAnalysisController` cancels when the policy revision changes and checks again before result presentation. Branch and staged-exploration callbacks fence their results by policy revision. Offline and online session owners require `MOVE_SUBMISSION`, writable position and fresh source authorization for real moves.

## Behavioral baseline and coverage

| Workflow | Existing behavior and evidence | Baseline gap |
| --- | --- | --- |
| View / Analyze / Play | Modes are separate from source type; policy-authorized engine lines can be browsed temporarily in View or Analyze, while persistent branch edits and `insertline` require Analyze. `test_analysis_modes.py`, `test_analysis_line_viewer.py` and `test_analysis_workspace.py` cover ownership and policy checks. | Dialog routing still contains duplicated mode checks; NVDA focus/speech for both dialogs remains a manual check. |
| Offline moves | Session owns legal move state, clocks, history and results; controller renders session snapshots. Unit tests cover move/revision and session behavior. | Native focus, speech and modal promotion are manual NVDA checks. |
| Online moves | Server snapshots are authoritative; request-specific pending moves reconcile HTTP and stream races. Mocked session/stream tests pass. | No live authenticated game was used for this baseline. |
| PGN history | `PGNReview` navigates a copied board; failed imports are validated before replacement. Unit tests cover parsing and cursor movement. | Combined dialog restoration is not exercised headlessly. |
| Spectator history | Confirmed history is capped to confirmed snapshots; cursor can stay historical while live state advances and can return to live. `test_spectator_session.py` covers this. | Native watcher dialog construction and focus restoration are not tested. |
| Engine analysis / lines | Shared serialized service and `AnalysisJobManager` associate ordinary, branch and staged results with workspace/source/policy identity. Tests cover same-FEN cancellation, two workspaces, workspace close, policy/source invalidation, staged cancellation and timeout. | Wx event ordering, live UCI shutdown and native controls still require NVDA runtime acceptance. |
| Branch navigation | Tree supports root/parent/undo/redo and siblings; `BoardWorkspaceSession` dispatches the same branch and staged-line commands for PGN/offline and spectator sources. | Focus, accessible labels and speech after those actions still need NVDA runtime acceptance. |
| Command field | Parser and typed `CommandResult` preserve nested acceptance, asynchronous input-clear policy and parse/policy errors. Workspace dispatch rejects branches from another source session while retaining valid frozen branches as live cursors advance. | Real command-field focus and speech timing still need NVDA runtime acceptance. |
| Fair play | Shared `PolicyService` decisions deny offline, PGN, spectator/broadcast, branch and temporary-preview engine work when account activity is active or unknown; revision changes cancel searches and fence late results. Source owners gate real moves. Policy, controller, engine, spectator, offline-session, online-session and stream tests cover these boundaries. | NVDA speech for stable denial explanations and live account reconnect behavior still need runtime acceptance. |
| Window lifecycle | Dialog lifecycle helpers cover modal/modeless close behavior; services expose close/shutdown. | No real NVDA unload/reload was performed on the current PR head. |

## Phase 1 defect fixes and evidence

1. `WatchGameDialog` now initializes focused square and orientation from `SpectatorBoardViewState` before deriving its analysis square. `tests/unit/test_spectator_view_state.py` covers the default values and focus-derived square. Native dialog construction remains an NVDA/wx check.
2. `AnalysisNode.destination_square` is `None` at the branch root and supplies the move destination elsewhere. Both line-navigation paths preserve their current square at the root instead of slicing `None`; branch tests cover the root → two moves → back to root cursor sequence.
3. `execute_board_command` returns a `CommandResult` with separate acceptance and input-clear policy. Both dialog dispatchers propagate nested outcomes; rejected commands retain their text, and online move text remains until Lichess confirms or rejects the request. Command, controller, analysis-mode, spectator-session and online-session tests pass.
4. Keyboard square activation and command moves enter the isolated Analyze branch before applying the historical-source guard. `historical_position_blocks_real_move` keeps historical Play/View moves blocked. Pure-Python tests cover Analyze, Play and View decisions.

View restoration tests now assert the captured source position ID/FEN, focused square and board orientation for PGN and spectator sources. Engine-controller tests deliver a canceled callback after a new search starts at the same FEN and verify the older result is ignored.

## Phase 2 application contracts

`application.interaction_mode` and `application.commands` are the canonical definitions; the legacy controller modules re-export those same objects. `application.workspace` adds frozen `SourceIdentity`, `PositionRef`, `DisplayPosition`, `WorkspaceSnapshot` and `WorkspaceEvent` models. The position reference uses source and cursor identities in addition to FEN, while the snapshot separates its source position from exactly one displayed position. Display kinds distinguish source view, analysis branch and temporary engine preview. The models do not mutate authoritative sessions and import neither wx nor NVDA.

Transition coverage includes authorized/denied modes, repeated Analyze selection, source navigation, focus/orientation restoration, live-update branch isolation and engine-preview isolation. Shared command execution moved in Phase 3; formal source ports and adapters were added in Phase 4.

## Phase 3 shared workspace

`application.analysis_modes` is the canonical pure-Python location for `AnalysisModeCoordinator`; `ui.analysis_modes` remains a compatibility re-export. Each PGN/offline and spectator dialog composes a `BoardWorkspaceSession`. It owns common command routing, workspace revisions and command/close events, and dispatches mode transitions, branch creation/moves/navigation, staged-line selection/read/step, branch analysis requests, engine variation selection fallback and stop-analysis requests through injected callbacks. Source-history commands leave Analyze for View before the adapter changes its cursor. Before branch commands, the workspace checks that the active branch belongs to the source session and is still registered under its stable source-position key. A source cursor may advance while a branch remains frozen, including spectator live updates. Async callbacks remain fenced by branch object, branch position, mode, policy and lifecycle checks.

The session does not own rendering, source cursors, engine/network services or speech. Dialogs still implement source-specific history and live-follow behavior, offline/online real-move submission, clock/opponent announcements, UCI work scheduling and wx focus/rendering. `BoardWorkspaceSession` unit tests cover accepted and denied modes, common tree/line commands, hypothetical move atomicity, typed asynchronous outcomes, stale source, subscriptions, close events and post-close rejection. NVDA behavior remains manual.

## Phase 4 position source adapters

`application.position_sources` defines separate structural protocols for reading the current immutable `PositionRef`, navigating validated history and submitting a real move. `HistoryState` reports cursor bounds and whether live-follow is available/current. Source IDs are stable for an adapter instance; cursor IDs distinguish positions, and the `PositionRef.revision` carries each owner's revision semantics. Change listeners are removed through idempotent unsubscribe callables and run on the publishing thread.

`OfflineGamePositionSource` delegates revision-bound requests to `GameSession`. `PGNReviewPositionSource` navigates an independent `PGNReview.fork()` cursor and does not implement `MoveSubmitter`. `OnlineGamePositionSource` builds its history only from confirmed server UCI moves, preserves a pinned history cursor across live updates, returns the exact session request ID for a submitted live move and delegates revision enforcement/reconciliation to `OnlineGameSession`. That session publishes immutable snapshot changes after releasing its lock. `SpectatorPositionSource` and `OfficialBroadcastPositionSource` wrap the same `SpectatorCursor`; the latter changes only the source namespace. Neither read-only type implements move submission. Fair-play checks remain in existing policy/controller/service boundaries rather than being inferred from a protocol.

## Phase 5 engine preview and analysis workspace

`application.engine_line_viewer.EngineLineViewer` owns ranked temporary engine lines and a separate cursor over a copied board. It validates replayed UCI moves, supports candidate selection, forward/back and return-to-root, and fences the viewer by source position identity. It never creates or changes `AnalysisBranch` nodes. `engine.variation.VariationNavigator` is a compatibility alias during migration.

`application.analysis_workspace.AnalysisWorkspace` owns branches keyed by source session and source position, validates branch ownership for move/navigation/evaluation operations, and explicitly inserts a selected line only after validating every move. Insertion reuses equivalent children at the same parent, preserves siblings and attaches final-position exploration scores when available. `AnalysisModeCoordinator` composes this persistent tree with the temporary viewer. Policy-authorized line search, selection, reading and stepping are available in View and Analyze; persistent branch edits and the `insertline` command require Analyze. Both PGN/offline and spectator dialogs use the application viewer for direct candidate previews and staged lines. Delayed results are rechecked against source identity, branch position, mode, policy and workspace lifecycle.

## Phase 6 centralized policy service

`PolicyService` now returns immutable allow/deny decisions with stable reasons for missing source capability, correspondence restrictions, context restrictions, active or unknown account activity, read-only positions and stale source authorization. A never-connected offline installation stays usable; after sign-in or a restored marker, unknown activity blocks engine assistance until an authoritative playing-games refresh. Policy revisions invalidate captured decisions and cancel current `EngineAnalysisController` work. The account stream reports state transitions and immediately feeds game start/finish activity into the policy service from its worker; lifecycle transitions also invalidate in-flight account-list refreshes. The protected marker stores active IDs as unconfirmed and has a separate unknown sentinel; marker revision checks make close persist freshness changes even after an authoritative empty refresh. Explicit disconnect marks policy unknown and saves the sentinel before clearing the account-stream reference; disconnect remains open if a required marker cannot be saved. Offline adapter moves and their owning sessions both authorize `REAL_MOVE_SUBMISSION` against writability and source freshness.

Focused Phase 6 final verification: policy, position-source, account-stream and offline game-controller tests → **43 passed** on Python 3.13.17. This includes stream-reconnect refresh fencing, disconnect marker serialization/restoration, and the offline adapter's read-only move denial.

## Phase 7 centralized asynchronous job coordination

`application.analysis_jobs.AnalysisJobManager` owns immutable tickets and snapshots for requests across shared-engine workspaces. Tickets carry a stable job ID, manager-monotonic request generation, workspace ID, source ID, source-position ID, authorization context and policy revision. Snapshots distinguish owner invalidation from pending, successful, failed and engine-cancelled completion. Superseding or canceling a pending job revokes its result identity under lock; invalidation callbacks run after lock release so owners can stop engine I/O without manager lock inversion. The retained history is bounded to 256 snapshots.

`EngineAnalysisController` registers ordinary and spectator searches with the manager, validates the captured source/policy before acceptance, and subscribes to invalidation so a superseding workspace stops its old search. `EngineExplorationService` registers its parent ticket for a staged MultiPV sequence; invalidation cancels its timer and stops the active stage without invoking a stale result callback. Both NVDA workspaces submit direct branch searches through the same ticket contract and use `wx.CallAfter` before rechecking the ticket, source identity/position, context, policy revision and branch. `ChessDialog` composes one manager with the shared engine service and passes it to Watch Live and broadcast viewers under distinct workspace IDs. The old search-ID-only result fence was removed.

Review follow-up adds explicit cancellation and cleanup when an ordinary search's source identity changes during registration or before result delivery. A shared application helper now requires ordinary and direct-branch callback FEN and position IDs to match the captured ticket, source, context and policy revision before acceptance. A current engine-reported cancellation now records a distinct cancelled completion and diagnostic; owner-triggered invalidation still revokes the ticket before engine cleanup. Phase 7 verification at implementation time on Python 3.13.17: full `python -m pytest` → **664 passed**; Ruff passed; in-memory compilation of 71 non-vendor production files passed; SCons built `accessibleLichess-0.1.0.nvda-addon`; package validation passed; `git diff --check` reported only configured LF-to-CRLF working-copy notices. Review feedback was applied to the stale-result paths; that run did not include the later cancellation-result regression or the final Phase 10 changes.

## Phase 8 NVDA presentation adapters

`ui.workspace_dialog` now owns `ChessDialog`; `ui.spectator_dialogs` owns `WatchLiveDialog`, `OfficialBroadcastsDialog` and `WatchGameDialog`. The plugin module is reduced to retained-window lifecycle, navigation, service composition and compatibility re-exports. The structural `WorkspaceHost` protocol keeps the spectator module independent from both the plugin and workspace implementation. Accessibility naming, key-event conversion, NVDA speech delivery and config registration live in `ui.accessibility`, `ui.keyboard_adapter`, `ui.nvda_speech` and `ui.settings_adapter`. Existing dialog code and shared manager wiring were moved without changing its owner.

Phase 8 final verification on Python 3.13.17: keyboard, boundary, job-manager and engine-controller focus → **41 passed**; full `python -m pytest` → **674 passed**; `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` passed; in-memory compilation of 77 non-vendor production files passed; SCons built the add-on; package validation passed; archive inspection confirmed all six new UI modules; `git diff --check` reported only configured LF-to-CRLF notices. NVDA screen-reader speech, focus, native accessibility labels and key interception remain unverified on this branch.

## Phase 9 persistence and diagnostics

Existing PGN save/load/resume, NVDA preference configuration, protected account-marker and Windows Credential Manager boundaries remain in place. No database or analysis-tree persistence was added; branches and engine previews stay session-only. `application.diagnostics` defines immutable events and a sink port, while `infrastructure.logging_diagnostics` logs only kind, operation, outcome, stable reason and correlation metadata. Workspace command/source navigation, policy denial, analysis-job lifecycle/stale rejection and add-on shutdown events are correlated where an owning command or job ID exists. Sink errors are isolated and privacy tests reject board, move, account/game and credential content.

Phase 9 focused persistence/diagnostics/policy/job tests: **97 passed**. Final Phase 9 verification on Python 3.13.17: full `python -m pytest` → **684 passed**; Ruff passed; in-memory compilation of 80 non-vendor production files passed; SCons built `accessibleLichess-0.1.0.nvda-addon`; package validation passed; archive inspection confirmed the diagnostic application contract and logging adapter are packaged. Windows Credential Manager, NVDA runtime behavior and real-account flows were not exercised.

## Phase 10 architecture enforcement and typing

`scripts/check_architecture.py` resolves absolute and relative imports and fails on forbidden imports from domain, application, policy, engine, infrastructure and other non-UI production modules. NVDA/wx imports are permitted only in UI adapters and the plugin composition root. Its AST checks also flag direct writes/mutator calls against named authoritative state fields from UI adapters, obvious UI-object mutations in engine code, and internal import cycles. It verifies the stable add-on name and package entry points, rejects changes under the vendored python-chess tree, and accepts a base ref so CI detects vendor edits in a pull request. Unit tests exercise permitted examples and each forbidden boundary. CI checks out full history and runs the checker against the pull-request base.

Pyright now checks the application package using the bundled python-chess path. The first run exposed optional branch/viewer values and an untyped engine-line union; those contracts now use explicit narrowing and application commands reject absent move/rank arguments without mutating a branch. No runtime behavior or storage format changed.

Phase 10 and engine-cancellation follow-up verification on Python 3.13.17: architecture-boundary tests → **11 passed**; full `python -m pytest` → **697 passed**; `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` passed; `python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application` → **0 errors, 0 warnings**; `python scripts/check_architecture.py --base-ref origin/main` passed; in-memory compilation of 80 non-vendor files passed; SCons built `accessibleLichess-0.1.0.nvda-addon`; package validation passed. The AST checker is a source-level guardrail: dynamic imports, aliases, callback behavior and real worker/UI scheduling still need review or runtime validation.

## Remaining verification limits

- Phase 1 verification on Python 3.13.17: `python -m pytest` → **563 passed**; Ruff, SCons and archive validation passed.
- Phase 2 verification on Python 3.13.17: `python -m pytest` → **577 passed**; Ruff, SCons and archive validation passed; `git diff --check` reported only configured LF-to-CRLF notices on new compatibility shims.
- Phase 3 focused verification on Python 3.13.17: workspace, command, mode, variation, spectator-view, workspace-contract, session, engine and Lichess tests → **233 passed**; full `python -m pytest` → **604 passed**; Ruff, SCons, add-on archive validation and `py_compile` passed. `git diff --check` passed with expected LF-to-CRLF working-copy warnings.
- Phase 4 focused verification on Python 3.13.17: position-source, online-session, spectator-session, PGN and offline-session tests → **51 passed**; full `python -m pytest` → **610 passed**; Ruff, SCons, add-on archive validation, `py_compile` and `git diff --check` passed. The diff check reported only configured LF-to-CRLF working-copy notices.
- Phase 5 focused verification on Python 3.13.17: line viewer, analysis workspace/modes, shared board workspace and command tests → **157 passed**; full `python -m pytest` → **619 passed**; Ruff, SCons, add-on archive validation and in-memory compilation of 78 Python files passed. `git diff --check` passed with configured LF-to-CRLF working-copy notices. An independent review found and verified fixes for direct spectator evaluation attachment and an offline-session preview-isolation regression test.
- Phase 6 final verification on Python 3.13.17: full `python -m pytest` → **647 passed**; `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` passed; in-memory compilation of 71 non-vendor Python files passed; `scons` built `accessibleLichess-0.1.0.nvda-addon`; `python scripts/validate_addon_package.py` passed; `git diff --check` reported only configured LF-to-CRLF working-copy notices. Independent review rechecked refresh fencing, marker freshness across disconnect/restart and the offline adapter move boundary. NVDA runtime checks remain unperformed.
- Pyright checks `accessible_lichess/application` in CI; other packages are not part of that type-check scope.
- No NVDA runtime checks have been performed on this branch. The accessibility checklist remains the acceptance record for focus, speech, key routing, command-field behavior and live online confirmation.

## Existing boundaries to preserve

- `python-chess` remains the only chess-rules engine.
- Offline, online, spectator and PGN state retain their distinct owners; online state remains server-authoritative.
- Engine preview remains temporary; hypothetical branches never submit real moves.
- Stream and engine workers never mutate wx/NVDA state; UI updates remain marshaled to the UI thread.
- Account-wide fair-play tracking and service-level authorization remain in force.
- Offline boards and PGN review remain usable without network, credentials or an engine.
- `accessibleLichess`, `accessible_lichess`, add-on metadata and vendored chess code keep their current identities and contents.

## Second-pass reliability consolidation — 2026-12-07

This pass consolidated behaviors that previously had separate implementations, and corrected the earlier assumption that directory-level modularity was sufficient.

- `lichess/streaming/` owns `rate_limit`, `retry_policy` and `lifecycle`; the four stream services are thin adapters over one runner. Consecutive-failure budgets replace lifetime counters, and HTTP 401/403/404/5xx/429 are classified once.
- `presentation/connection_status.py` owns account, game, spectator and PGN-export announcement planning, used by both large dialogs.
- `application/operations.py` extends the analysis-job ticket idea to completed-game import and PGN save; `BoardWorkspaceSession` now receives its inspection/line formatters by injection, keeping `application` free of `presentation` imports.
- `SpectatorSession.synchronized` separates transport connectivity from an authoritative position.
- `OnlineGameSession` connection generations distinguish a stale replay from an authoritative correction after reconnect; same-generation rollback remains rejected.
- `offline.persistence` is the single PGN writer: atomic replace, immutable pre-serialization snapshot, and centisecond clock rounding.
- Tests added: shared lifecycle and failure classification, per-service transient recovery and terminal reasons, contract tests for non-finite `Retry-After` across all four streams, operation-ticket supersession, seeded stateful ticket sequences, spectator synchronization and archive-safe persistence.

Known limits: account, game and spectator NDJSON streams still have no read timeout because they are legitimately idle between events; live Lichess rollback and NVDA runtime behavior remain unverified.

## Domain consolidation — 2026-12-07

- `chess_core.board.resolve_move_notation` is the only user move-text resolver; `resolve_uci_move` is the typed engine/line entry point. Play, Analyze branches, `ChessController.play_notation` and engine PV replay all use them, so case folding, castling `+`/`#` suffixes and null-move rejection behave identically. Undocumented per-workspace parsers were removed.
- `sessions.models.ClockSnapshot` and `GameResult` reject non-finite values and scores that contradict their winner.
- `EngineService.active_search_id` plus a terminal cancelled result for a superseded request: an engine opponent move can no longer be silently dropped. `EngineOpponentController.cancel()` stops only its own request and re-requests after an externally superseded one.
- `OperationCoordinator.advance_generation()` retires its live tickets immediately instead of leaving them `RUNNING`.
- `application/exploration_origin.py` is the single rule for where an exploration starts: `line`, `lines` and `nextline` continue from the displayed preview ply and keep the result rooted at the original position. The duplicated condition in both board dialogs was removed.
- Tests added: `test_move_resolver_contract.py`, `test_exploration_origin.py`, castling-suffix and null-move cases, superseded-engine-request liveness, value-object validation, generation retirement, and `tests/conftest.py` so one test file can run in isolation.

## Fourth audit — 2026-12-07

### Verified findings and outcome

| Finding | Severity | Evidence | Outcome |
| --- | --- | --- | --- |
| Engine configuration truncated fractional analysis time | P2 | `engine/configuration.py` accepted `0 < t <= 600` but saved `int(t)` into an integer NVDA spec; 0.5 s became 0 and 1.9 s became 1 | **Fixed.** `TIME_LIMIT_MIN_SECONDS`/`TIME_LIMIT_MAX_SECONDS` and `_whole_seconds()` are the one definition; validation normalises to whole seconds and serialisation is then lossless. Values below 1 s are rejected instead of silently stored as 0. |
| `LichessGameHistory.import_game` parsed the same PGN twice and required a controller | P2 | `import_game` parsed, then called `controller.load_pgn`, which parsed again; the dialog had already moved to `fetch_game` + `load_review` | **Fixed.** `import_game` deleted and the controller dependency removed; `save_game` reuses the validating `fetch_game`. |
| OAuth callback timeout did not bound an accepted connection | P1 | `server.timeout` only bounds `accept()`; CPython sets the accepted socket blocking, so the handler blocked in `readline()` | **Fixed.** `_CallbackServer.get_request()` applies a bounded socket timeout, `handle_error` is silenced, and the deadline/cancel loop resumes after a stalled request. |
| Any `/callback` request ended the sign-in attempt | P2 | The handler set the completion event before `complete()` validated state | **Fixed.** The handler answers 403 and keeps waiting unless the query state matches the pending request. |
| Cancellation did not cover token exchange, validation or credential commit | P2 | `complete()` never consulted the cancel event; the token was stored and then revoked by the dialog | **Fixed.** `complete(..., cancel_event=...)` checks after callback validation, after the exchange and immediately before `credentials.save`, so a cancelled sign-in commits nothing. |
| Resume replayed history against a running clock | P1 | `OfflineGameSession.__init__` started the clock; `resume_game` replayed every move through `request_move`, applying real elapsed time and the increment before overwriting them | **Fixed.** `RestoredSessionState` + `OfflineGameSession.restore()` rebuild board, undo stack, clock history and clock without starting it or generating gameplay. `resume_game` calls only that, and the dialog builds the session before any save prompt so a failure never installs a partial session. |
| `request_id is None` could not detect a rejected restore | P1 | `request_move` returns a fresh UUID before validating, and the clock-history length check was skipped when a session had no clock | **Fixed** by removing replay: an illegal or inconsistent history raises before the session exists. |
| Clock restoration accepted an active side that contradicted the board | P2 | `_clock_snapshot` only checked membership in `{white, black, None}`; an absent side left `GameClock` permanently paused, so RESUME never restarted the clock | **Fixed.** Restore validates each history entry against the position after its move, rejects a contradictory saved side, and normalises an absent side to the side to move. |
| Collection loading validated re-serialised PGN | P2 | Vendored `MOVETEXT_REGEX` drops unmatched tokens without a `game.errors` entry, so the regenerated game hid them from `validate_movetext` | **Fixed.** `parse_pgn_collection` validates each game's original text slice (via `StringIO.tell()`) and builds the review with `PGNReview.from_game`, removing the re-serialisation. |
| Single-game parsing ignored trailing games | P2 | `PGNReview.from_stream` called `read_game` once and never checked for a second game | **Fixed.** `_parse_single_game` rejects a second game; `validate_movetext` is public and shared. |
| Policy revision notifications could carry a newer revision | P2 | `_bump_revision_locked` captured listeners, but `_notify` re-read `self._revision` outside the lock | **Fixed.** The committed revision is captured with the transition and published once, in order, outside the state lock. |
| Permissive capability fallback | P2 | `capability_allowed` ended with `return True` | **Fixed.** An explicit `_ALLOWED_CONTEXTS` matrix fails closed for any unlisted capability; the existing permissions are preserved and covered by an exhaustive test. |

### `readline` move list window

`readline` now opens NVDA's browseable message instead of speaking the SAN line. `application/line_document.py` owns `LineHistory`, `MoveDocument` and `numbered_moves`; `BoardWorkspaceSession` receives one injected `line_history` provider and returns the document in `CommandResult.document`; `presentation/line_document.py` renders headings and list items; `ui/line_document_view.py` presents it and falls back to plain speech when the window cannot be shown; `ui/nvda_speech.deliver_browseable_document` feature-detects the `copyButton`/`closeButton` parameters so NVDA 2024.1 (which has neither) still works. Both dialogs share one `_present_command_result` path, and `CommandField` now takes that presenter instead of an announcer.

### Deferred from this audit

Capability-based OAuth scopes (3.2), a shared `GameRecord` (4.1), auth component decomposition (4.2), broader validated domain types (4.3) and a shared notification bus (4.4) remain recommendations; each needs a product decision or a larger blast radius than this pass.

## Fifth audit — 2026-12-07

### Verified findings and outcome

| Finding | Severity | Evidence | Outcome |
| --- | --- | --- | --- |
| Engine variations omitted the moving color | P1 | `engine/presentation.py` passed only SAN to `speak_san_move`; `Variation` carries no root FEN | **Fixed.** `chess_core.move_line.describe_uci_line` replays UCI from the exact analysis root into `MoveRecord`s; `presentation.engine_feedback` speaks from those records and every call site supplies `result.fen`. |
| Five independent move formatters | P1 | Board summary, history, gameplay, engine variation and exploration details each built their own text | **Fixed.** `presentation.move_speech` is the single wording authority (`describe_move`, `describe_san`, `describe_move_facts`, `format_history_move`, `move_notation`). `engine/presentation.py` was deleted. |
| The move list depended on punctuation to show color | P1 | `MoveDocument` produced `12. Nf3` / `12... Nc6` | **Fixed.** The document carries `MoveEntry(fullmove, color, san)`; `presentation.line_document` renders "12. White knight to f3" in the same headings, list items and Copy button. |
| Engine exploration speech exposed implementation terms | P1 | `Ply`, `rank`, `cached search`, `principal variation`, `Final position` reached normal speech | **Fixed.** Default speech says "move N of this line", "second choice", "suggested line", "Found part of the requested line"; the advanced report keeps depth, score and provenance. |
| Both workspaces duplicated engine announcements | P1 | Identical `f"Best move {rank}: ..."` strings in `workspace_dialog` and `spectator_dialogs` | **Fixed.** `presentation.engine_feedback.describe_best_move` and `format_evaluation` are shared; both dialogs call them and pass the analysis root. |
| Spectator could describe another position's last move | P1 | `_announce_last_move`/`_announce_capture`/`_announce_view` read `cursor.last_move_record` while legal moves used `_display_board`; `_display_board` was rebuilt from a FEN with no stack | **Fixed.** `_display_board` now keeps the variation/branch stack, `presentation.position_subject.last_move_of_display` states the subject, and `SpectatorSession.last_move_record` was removed. |
| Confirmation searched for the first matching UCI | P2 | `_confirmed_move_announcement` returned at the first `uci == pending.uci` | **Fixed.** `presentation.move_confirmation.confirmed_move_record` locates the move at `len(pending.base_moves)`, requires the prefix and that index to agree, and falls back to a generic confirmation. |
| Spectator queries used game-event priority | P2 | Query methods called `_announce()` with the default category and priority | **Fixed.** `presentation.speech.FeedbackKind`/`feedback_level` map interaction type to category and priority; both dialogs accept `kind=` and every user query uses `USER_QUERY`. |
| Clock warnings lagged behind the real time | P2 | `ClockWarningTracker` returned the highest unreported threshold | **Fixed.** All crossed thresholds are marked and the actual reading is announced ("White has 8 seconds remaining"); zero components are omitted from clock speech. |
| Raw exception text could reach speech | P2 | 22 `_announce(str(error))` sites | **Fixed.** `presentation.engine_feedback.describe_feedback_error` keeps hand-written validation text, maps filesystem failures and hides unknown internals; engine codes use `describe_engine_error`, which gained stage/overall timeout, permission and stale codes. |

### Single authorities established

- `chess_core.board.MoveRecord` carries move number, color, castling, en passant, promotion, check and checkmate; `record_move` is public.
- `chess_core.move_line.describe_uci_line` is the only engine/imported-line replay rule.
- `presentation.move_speech` owns all move wording; `presentation.engine_feedback` owns all engine speech.
- `presentation.line_document` owns document rendering; `application.line_document` returns `MoveEntry`/`MoveSection` facts and `CommandResult.move` carries one `MoveRecord`.
- `presentation.position_subject` owns which position feedback describes.
- `presentation.move_confirmation` owns confirmed-move identity.

### Deferred from this audit

A separate "copy chess notation" action is not wired: `render_move_document_notation` exists, Copy still yields the natural-language list, and PGN export remains the notation path. "Move origin" was kept instead of renaming it "selected" because it states a different fact from focus. Full semantic feedback-event objects for every announcement were not introduced; `FeedbackKind` is the inference layer without rewriting every call site's intent. A live spectator variation, a real OAuth round trip, Windows Credential Manager and disk-failure wording remain unverified by tests.

### Official broadcast browser refactor — 2026-12-08

Official broadcasts remain distinct from the Arena flow. The round session now owns stream event draining, generation fencing, confirmed history, cooldown-scheduled PGN correction and stale-result checks. The wx dialog timer applies bounded batches and renders snapshots. Direct Lichess event/round/game URLs are validated before resolving through the authenticated client; recent preferences contain bounded identities/display names only; typed commands reuse the filter and navigation contracts. Architecture checks cover model/presentation and UI/network/session ownership boundaries.

`docs/superpowers/specs/2026-12-08-broadcast-browser-refactor-design.md` captures the target boundaries. `scripts/benchmark_broadcast_updates.py` measures synthetic queue and bounded-drain behavior, with rendering count explicitly estimated from dispatch batches rather than measured in wx. The benchmark compares the earlier 256-event queue threshold with the production 2048-event capacity; results and limits are recorded in `docs/broadcast_performance_benchmark.md`.

### Live position identity and sound feedback — 2026-12-08

`PositionRef.same_analysis_target()` excludes transport revision while retaining source, cursor and FEN identity. Online cursor IDs hash the confirmed move prefix; spectator cursor notifications distinguish source advancement from displayed navigation and history corrections. `GameUpdate` classifies snapshots into move, metadata, clock, history, correction, connection and result categories. Online snapshot application reuses its validated move-history cache for metadata-only revisions; the dialog skips a full board render when only clocks or metadata changed. `EngineAnalysisController` compares its active semantic target before invalidation, while preserving existing job and authorization fences.

The invalidation chain was: online adapters published a fresh `PositionRef` for every snapshot revision; equality-based subscribers treated a clock refresh as a different position; controller observers then cancelled the analysis job and cleared results. Spectator analysis also cleared its temporary override on any cursor source notification. Semantic equality and explicit cursor-navigation/correction signals now separate those events. Tests cover clock-only suppression and a spectator variation that survives a live move but clears on explicit navigation. Native UI variation state still requires installed NVDA acceptance.

`application.sound_events` and `presentation.sound_feedback` define semantic cues from validated move facts; `SoundFeedbackService` and `SoundCoordinator` deduplicate stable accepted moves; `ui.sound_player` uses a bounded worker and NVDA's wave output. The bundled pack is original synthesized GPL-3.0-or-later audio. The user-supplied pack resolver validates manifest paths and a 2 MiB file bound. See [live board synchronization](live_board_synchronization.md) and [board sound architecture](board_sound_architecture.md). Automated checks do not verify audible NVDA output, live Lichess delivery or wx focus behavior.

## Server-synchronized clocks — 2026-12-08

Remote countdown math is centralized in `application.synchronized_clock.SynchronizedClock`, with typed source, freshness and lifecycle contracts in `application.clock_models`. Board API measurements are sampled before UI dispatch; spectator and broadcast owners preserve their distinct timing limitations. The UI reads an atomic pair and updates clock-only text, independently from position, focus, history and engine state. Broadcast PGN `%clk` and `%emt` entries are retained per ply for fixed historical reports. `clock live` reads the latest live reading while a user reviews history. Public spectator clocks remain non-ticking estimates because Lichess's delayed JSON has no live active-color field. See [clock synchronization](clock_synchronization.md); deterministic coverage and installed-NVDA acceptance are recorded there and in the checklist.
