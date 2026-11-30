# Phase 6 Central Policy Service Plan

**Goal:** Make authorization decisions consistent across application commands, engine execution/result presentation, and real-move submission, while preserving protected account activity and failing closed when a connected account's activity is stale.

**Spec:** Phase 6 of the user-provided ChessBeacon production architecture master prompt.

## Design decisions

- Add a pure-Python `PolicyService` in `policies` that owns account-wide active-game IDs, whether account activity is relevant, whether the last account state is authoritative, and a monotonic policy revision.
- A never-connected installation with no saved active-game marker keeps the existing offline-only behavior. Once a protected marker exists or sign-in/reconciliation begins, unknown or stale account activity denies engine recommendations until an authoritative account refresh succeeds.
- Return immutable `PolicyDecision` values with stable reason codes and the revision used for the decision. `PolicyError` keeps its string behavior while exposing the stable code.
- Represent source capabilities explicitly. Engine analysis/result presentation and hypothetical analysis require `ENGINE_RECOMMENDATIONS`; real move submission requires `MOVE_SUBMISSION` plus a writable position and fresh source authorization. Account-wide activity blocks engine assistance, not ordinary moves through the owning game session.
- Keep the chess context matrix in the policy service. UI modules request decisions and show their explanation; they do not maintain their own account/activity policy rules.
- Preserve defense in depth: application mode/command checks, engine source/service checks, result revision checks, and checks at actual offline/online move owners.

## Tasks

### Task 1: Build the policy authority

**Files:** `policies/capabilities.py`, new `policies/service.py`, policy tests.

- [x] Add stable policy action/reason enums and immutable request, account snapshot and decision models.
- [x] Centralize source capability, game-context, correspondence, account activity, freshness and writable-position decisions.
- [x] Add account marker restore, unknown/stale, active-game register/remove and authoritative reconciliation operations with revision changes.
- [x] Add require/evaluate helpers and preserve `PolicyError` compatibility while carrying reason codes.

### Task 2: Make controllers and sources use the authority

**Files:** `controller/controller.py`, `controller/game_controller.py`, `sessions/spectator.py`, account lifecycle in `nvda_integration.py`.

- [x] Move active competitive game ID ownership into the shared policy service while preserving the controller's public read/transition APIs.
- [x] Route capability checks and Analyze transitions through policy decisions.
- [x] Reuse the same service for spectator and broadcast analysis sources.
- [x] Mark account state stale on sign-in/reconnect/failure; clear staleness only after authoritative refresh. Restore a saved marker as active and unconfirmed.
- [x] Route real offline and online move submission through `REAL_MOVE_SUBMISSION`, passing source capability, writability and source authorization freshness.

### Task 3: Fence execution and result presentation

**Files:** `engine/controller.py`, branch/exploration callbacks in `nvda_integration.py`, relevant engine tests.

- [x] Keep engine-service authorization checks, but make them read the central policy service through the owning source.
- [x] Capture policy revision at search acceptance and reject results when it changes before presentation.
- [x] Apply the same revision fence to direct branch analysis and staged exploration results.
- [x] Replace dialog-specific fair-play explanations with the stable decision explanation.

### Task 4: Exercise account-wide enforcement and document it

**Files:** policy/controller/engine/session tests, `docs/engine_integration.md`, `docs/analysis_modes.md`, `docs/architecture.md`, `docs/architecture_inventory.md`, this plan.

- [x] Test engine denial from offline, PGN, spectator, official broadcast, analysis branch, temporary preview and a retained workspace when account activity is active or unknown.
- [x] Test an activity/freshness revision change during a running search and prove the result is not delivered.
- [x] Test real moves only through a source with MOVE_SUBMISSION and a fresh, writable position.
- [x] Run focused/full tests, Ruff, source compilation, SCons, package validation and `git diff --check`.
- [x] Record NVDA runtime authorization messaging as unverified until manual acceptance.

## Exit criteria

- All workspaces receive the same account-wide engine authorization decision and stable denial reason.
- Unknown/stale account state fails closed after the account becomes relevant; an authoritative empty reconciliation restores allowed contexts.
- No result accepted under an obsolete policy revision can be presented.
- Real moves are authorized by the owning source and its current writability.
- Existing engine-service checks and protected startup marker behavior remain.
