# ADR 0001: Modular monolith and workspace state ownership

**Status:** Accepted for staged migration

**Date:** 2026-11-30

## Context

ChessBeacon combines chess rules, offline and online sessions, PGN review, spectator streams, engine analysis and NVDA/wx presentation in one add-on package. `nvda_integration.py` composes the current workflows and contains duplicated command dispatch. The product must preserve offline-first use, Lichess server authority, account-wide fair-play restrictions, keyboard accessibility and existing add-on/package identity while application behavior becomes independently testable.

## Decision

Use a modular monolith with ordinary constructor injection and dependency direction from presentation to application to domain. Infrastructure adapters implement application needs; the domain continues to use bundled python-chess for chess rules. Do not introduce a service container, database server, microservices or generic state framework.

The canonical application package owns interaction modes, parsed board-command contracts, structured command outcomes, and immutable workspace boundary models. `SourceIdentity` plus `PositionRef.cursor_id` identify a source cursor independently of FEN. A `WorkspaceSnapshot` contains one source position and exactly one separately identified display position, including focus and orientation. Display kind distinguishes source view, analysis branch and engine preview. Existing controller import paths re-export canonical command and mode types until consumers migrate.

Authoritative state remains with the owning offline, online or spectator session. PGN review owns a copied history cursor. Analysis branches own hypothetical moves rooted at a source position. Engine preview owns a temporary board and cannot mutate source or branch history. View state retains the selected source cursor, focused square, orientation and live-follow status.

Policy remains enforced at more than one boundary: application command acceptance, engine start/result delivery, and real-move submission. The account-wide active-game marker and existing service checks remain authoritative. Async work keeps request IDs, generations, source/position identity, cancellation and owner-lifecycle checks; cancellation invalidates results immediately, even if resource shutdown completes later.

`AnalysisModeCoordinator` and `BoardWorkspaceSession` are application services. The workspace dispatcher owns common mode, branch, staged-line and hypothetical-move decisions and publishes versioned snapshots/events; it validates that the active branch belongs to the current source session and remains registered under its stable source-position key. Live source cursors can advance while an analysis branch remains frozen and valid. The workspace delegates source navigation, engine mechanics, speech and rendering through callbacks. `ui.analysis_modes` remains a compatibility re-export during migration.

Migrate incrementally: stabilize current behavior, introduce contracts, extract shared workspace workflows, formalize source ports, separate preview from branch state, consolidate policy, coordinate jobs, and then thin the NVDA adapter. Keep proven session, Lichess and engine implementations where they already own the right responsibility. Preserve `accessibleLichess`, `accessible_lichess`, manifest IDs, storage formats and vendored licenses.

## Consequences

- Headless tests can verify value contracts and application behavior without importing NVDA or wx.
- Compatibility imports let current callers migrate without a broad rewrite.
- PGN/offline and spectator dialogs now share common mode, branch, staged-line and branch-analysis dispatch. Source navigation, clocks, real-game moves, engine scheduling and wx presentation remain in their adapters pending later phases.
- `BoardWorkspaceSession` depends on `AnalysisBranch` and policy errors and receives callbacks rather than formal source/engine ports. Future migration should preserve its focused orchestration role.
- Immutable snapshots make source and displayed positions explicit, while existing sessions remain the owners of mutable authoritative state.
- Runtime focus, speech, keyboard interception, native controls and authenticated Lichess behavior still require manual integration checks.

## Current implementation status

Phases 1–10 are implemented on `codex/production-architecture-refactor`: canonical workspace contracts and dispatcher, position-source adapters, separate branch and temporary-preview owners, centralized policy, shared analysis-job coordination, extracted NVDA presentation adapters, privacy-minimized diagnostics, AST-based boundary checks and application-package type checking. Existing PGN, preference and credential-store boundaries are preserved; analysis branches remain session-only. Static boundary checks intentionally cover direct dependencies and common mutation forms, while NVDA scheduling, focus, speech and native controls still require runtime acceptance.
