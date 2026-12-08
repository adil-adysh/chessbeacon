# Live Board, Sound and Analysis Stability Design

## Intent

Make ChessBeacon follow confirmed live moves while keeping its reviewed or hypothetical position stable. Prevent metadata, clocks, reconnects and duplicate snapshots from invalidating unchanged engine analysis. Add a shared, accessible chess sound system across offline, online, spectator, broadcast and review activities.

## Goals

- Separate transport snapshot revision from semantic source, history and displayed-position identity.
- Keep live source advancement independent from the user's displayed position and engine target.
- Route confirmed moves through one typed update contract, then update board, history, speech and sound without stealing focus.
- Keep reconnect handling, stale-event rejection, policy enforcement, worker ownership and UI-thread marshalling intact.
- Bundle only independently licensed or generated sound assets; support user-supplied packs without copying restricted Lichess assets.
- Prove deterministic behavior with regression tests and document live NVDA checks that cannot be automated here.

## Non-goals

- Changing the add-on ID, package name, OAuth contract or chess rules implementation.
- Submitting Lichess moves or mutating user accounts during empirical probes.
- Claiming installed NVDA acceptance from unit tests or a successful build.
- Redistributing Lichess Standard sound files unless their specific redistribution permission is verified.

## Constraints

- Keep application and presentation logic independent of wx/NVDA; adapters own native audio and controls.
- Use python-chess as the only chess-rules authority.
- Preserve the account-wide fair-play and authorization checks on every engine operation.
- Keep network, engine and audio work off NVDA's UI thread; bound queues and close owned resources.
- Preserve historical review, analysis branches, engine variation previews, focus and orientation while the live source advances.
- Continue to support Python 3.11+ source and the existing NVDA-compatible packaging model without runtime dependencies.

## Approaches

1. **Dialog-specific patches:** update each viewer and add local sounds. This is small initially but duplicates classification and leaves other activities inconsistent.
2. **Shared semantic update and feedback contracts (selected):** source/session owners publish semantic game changes; workspaces decide whether to follow or remain pinned; one sound planner/coordinator routes accepted events to an adapter. This follows existing position-source, workspace and policy boundaries and gives all activities the same rules.
3. **Replace stream/session architecture:** rewrite transport, round sessions and viewers together. This risks stable APIs and creates a broad review surface without being necessary to address the observed notification defect.

Approach 2 is selected by the task's requested architecture and fits the existing source/session/workspace boundaries. Implementation is staged: semantic identity and notifications first, then live-following and analysis behavior, then shared sounds, presentation/performance, packaging and documentation.

## Sound and licensing decision

Inspect current Lichess playback mappings and the asset-specific license inventory before selecting any upstream material. The default pack will use newly generated, attribution-documented audio if no compatible upstream set is available. A user pack is an optional filesystem source; missing or invalid files degrade silently to no sound. Sound preferences remain separate from speech verbosity and apply across open workspaces.

## Builder decisions

- Snapshot revisions remain monotonic synchronization/staleness tokens; semantic position comparison uses source identity, history location, relevant move-history context and normalized position contents.
- Explicit history review, engine preview and analysis branch pin the display/analysis target; only explicit Return to live unpins it.
- A normal following-live analysis may retarget on a confirmed new move when automatic analysis is enabled. Policy revocation always cancels prohibited work immediately.
- Confirmed live/offline moves play once. Initial history load, metadata, clock, duplicate and unrelated-game updates are silent. Catch-up after reconnect uses one latest-move cue at most.
- Native Windows playback must be asynchronous and owned by a reusable backend that can be stopped/closed during workspace shutdown.
- API probes stay opt-in and read-only. NVDA runtime checks are reported as unverified unless performed against the installed package.
