# Official broadcast browser refactor

## Status

Implemented on local `main` as a continuation of the broadcast foundation. Automated validation and installed NVDA acceptance are tracked separately; a package build alone is not an accessibility pass.

## Goals

- Keep Official broadcasts separate from the Arena spectator browser.
- Preserve public event discovery and make authenticated remote search/pagination explicit.
- Keep event, round and game filtering, stable selection and logical navigation in pure application state.
- Make one round session authoritative for confirmed game history, stream lifecycle, retries and corrections.
- Keep all HTTP and PGN parsing off NVDA's UI thread.
- Use native wx controls and NVDA labels, preserve read-only game viewing and existing fair-play checks.

## Boundaries

`application.broadcast_models`, `broadcast_filters`, `broadcast_navigation`, `broadcast_browser`, `broadcast_commands` and `broadcast_preferences` define data and behavior without wx or concrete clients. `sessions.broadcast_round.BroadcastRoundSession` owns one live/completed round, including bounded stream event draining, generation checks, confirmed history, correction requests, cooldowns and snapshots. Lichess clients and stream services are constructed in the NVDA composition root and injected through ports. `ui.broadcast_dialog` renders snapshots and forwards user actions; `ui.spectator_dialogs` presents a selected read-only game using the existing spectator workspace.

## State and lifecycle

- Discovery, local filters and remote search are distinct. Paging uses the submitted query and Lichess pagination metadata.
- Highlighting an event or round does not implicitly replace the committed event/round session.
- Replacing the account or round advances a generation. Delayed work from an earlier generation is ignored.
- Confirmed games remain available after disconnect or retry. Completed PGN loads do not start a persistent stream.
- Ambiguous PGN corrections trigger a round export. Corrections are coalesced, cooldown-scheduled and revision-checked; stale results cannot overwrite newer confirmed history.
- Stream events are drained in bounded batches. A batch produces one immutable snapshot for UI projection.
- Broadcast games expose no move-submission action. Engine access continues to use the shared capability/fair-play authority.

## Accessibility and convenience

The native browser supports hierarchical event/round/game navigation with Enter and Escape/Alt+Left/Back, event/round/game filters, concise row labels, on-demand event/game details, direct validated Lichess URLs, a bounded recently watched list, and typed quick commands. The quick command field is independent of board command input. Recent preferences retain only IDs and display names, never PGN or credentials.

Authenticated broadcast search, details, PGN export and round streaming use the existing OAuth PKCE flow and `study:read`. URL parsing accepts only supported HTTPS Lichess broadcast paths and never fetches an arbitrary URL.

## Validation

Pure-Python tests cover parsing, filtering/navigation, request generations, retry, stale correction rejection, cooldown and projection. Architecture checks prevent UI service construction and model-to-presentation imports. The benchmark measures queue enqueue/drain behavior for 1/20/100/500 games and a 1,000-update burst. Only actual installed NVDA observations count as accessibility evidence; outstanding checks stay marked pending in `docs/nvda_accessibility_test_checklist.md`.
