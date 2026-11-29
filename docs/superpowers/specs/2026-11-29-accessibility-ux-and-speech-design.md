# ChessBeacon UI/UX and speech design

## Intent

Make menu navigation, focus restoration, lifecycle handling and spoken feedback predictable for keyboard-only NVDA users. Preserve the existing chess, network, engine and session service boundaries. Use source inspection to identify confirmed defects and mark real NVDA behavior separately.

## Goals

- Route menu keys only when the expected menu control has focus and make one gesture cause one action.
- Distinguish opening an activity, returning to the menu, returning to a previous activity, closing a modal dialog, and add-on termination.
- Preserve live workspace/session state while hidden and restore a valid logical focus target when shown again.
- Route speech through a shared presentation service with category, priority, session context and semantic deduplication where appropriate.
- Keep repeated user-requested information available; keep background status quiet; suppress stale and duplicate session events.
- Record an interaction audit and align navigation/help/checklist documentation with observed implementation.
- Do not claim NVDA runtime success unless the rebuilt package is exercised in NVDA.

## Non-goals

- Rewriting chess rules, Lichess networking, engine behavior or fair-play policy.
- Redesigning the visual workspace wholesale or extracting all wx code from `nvda_integration.py`.
- Changing the add-on package/import IDs or introducing runtime dependencies.

## Constraints

- ChessBeacon's existing M0 module boundaries and current branch base (`826f0d2`) remain authoritative.
- The modeless main menu and workspace are retained with Show/Hide; short-lived modal dialogs use ShowModal and Destroy in a `finally` block.
- Worker threads do not touch wx controls or speak; UI work is marshalled to NVDA's GUI thread.
- Forced wx close events cannot be vetoed; add-on termination is not ordinary Back navigation.
- User-requested square/status reads are not deduplicated solely by message text.
- Actual focus, propagation and speech acceptance require installed-package NVDA testing.

## Approaches

1. **Replace the entire workspace and all speech call sites at once.** This could unify behavior broadly, but creates large lifecycle risk and would mix navigation work with unrelated gameplay controls.
2. **Incrementally harden existing boundaries (chosen).** Add pure navigation/key/focus/speech policies with deterministic unit tests, adapt the existing menu/coordinator/workspace, and update docs. This preserves the retained workspace and existing formatter models while making the high-risk transitions independently reviewable.
3. **Add an external speech queue/service.** This is unnecessary for the current synchronous `ui.message` sink and could add latency and more lifecycle state. A small coordinator with semantic IDs and a sink is sufficient.

## Proposed behavior

- Enter on the activity list activates its selected entry; Open relies on its button event; Back relies on its button event. F1/Escape are handled once by the menu key hook. Other keys and focus contexts pass through to wx.
- A normal close of the modeless menu invokes one back action and hides it when veto is allowed. A forced close is allowed to finish without calling an ordinary back transition. Add-on termination explicitly closes owned services and destroys owned windows.
- Navigation does not keep repeated menu entries. Returning to a workspace restores its last valid logical control; board-square and activity cursor state remain owned by their respective controllers.
- Speech events use typed categories (`user requested`, `game event`, `application state`, `background`) and priorities (`critical`, `user requested`, `normal`, `background`). The UI adapter delivers on the GUI thread. Dedup keys use semantic event identity plus session/revision for events that represent a single server transition; user-requested events remain repeatable. No general queue is added.
- Existing formatter functions remain responsible for common chess wording. The speech coordinator is responsible for delivery policy, not reconstructing domain data from prose.

## Builder decisions

- Preserve existing menu entry labels and current workspace layout unless the audit demonstrates a specific keyboard-navigation defect.
- Use a small, pure policy module where wx-free tests cannot import dialogs.
- Record any NVDA checks that cannot safely be run against the currently open user session as pending instead of changing that session without evidence.
