# Chessboard sounds

## Event planning and routing

Validated `MoveRecord` facts feed one pure planner. It selects one cue using capture, check, promotion, castling, then ordinary-move precedence. This uses python-chess-backed move facts, including en passant, and never parses speech strings. Origins distinguish live confirmed moves, offline moves, engine moves, hypothetical moves, history, variations, catch-up, results and alerts.

`SoundFeedbackService` applies the shared `SoundPreferencesStore`, maps stable move identities to events, and routes them through `SoundCoordinator`. The coordinator keeps a bounded 512-event deduplication window scoped by workspace. Reconnection catch-up plays at most the newest move; opening a position does not replay its history. Manual history steps use the cue for the move crossed, with distinct backward cues. Arrow attempts beyond the board and steps beyond available history use a boundary cue. Successful move steps speak the crossed move whether or not audio plays. Boundary attempts use speech when sound is muted or unavailable. Focused squares keep their accessible names. An open engine preview still plays the normal cue for a confirmed live move, including the latest cue from a catch-up batch. The separate engine-line sound setting applies to stepping through the hypothetical line. Result and low-time cues each honor their own preference. Speech and sound settings are independent.

## Audio backend and assets

`NVDAWaveSoundSink` sends PCM WAV to NVDA's `nvwave.WavePlayer` on a dedicated daemon worker. Its queue is bounded to eight events, sound buffers are capped at one and a half seconds, and master volume scales 16-bit PCM. Missing, malformed or unsupported files are skipped. Shutdown closes the bounded worker. No process, network access or extra Python dependency is used.

The bundled `sounds/chessbeacon` pack is procedurally synthesized by `scripts/generate_chess_sounds.py`; WAVs contain no sampled recordings. The adjacent `soundpack.json` maps semantic events to files. The pack and generator are GPL-3.0-or-later, documented in `sounds/chessbeacon/LICENSE.txt`. Lichess's default `public/sound` recordings are identified as non-free in its [license inventory](https://github.com/lichess-org/lila/blob/master/COPYING.md), so ChessBeacon does not copy them. The inspected Lichess sound names are maintained in its [SoundSet definition](https://raw.githubusercontent.com/lichess-org/lila/master/modules/pref/src/main/SoundSet.scala); they informed event coverage only.

Optional user packs stay outside the add-on and are selected with **Choose custom sound pack folder**. The selected folder must contain `soundpack.json`, a UTF-8 JSON object with `version: 1`, an `events` map from supported event names to WAV filenames, and optional `fallbacks` mapping an event to another event name. Files must be WAVs directly in the selected folder, at most 2 MiB each. For navigation, a reverse cue can use the corresponding forward cue from an older custom pack. If the pack has no navigation cue, the audio worker uses the bundled cue. Other missing mappings are silent unless the pack declares a fallback. The example structure is:

```json
{
  "version": 1,
  "events": {"move": "move.wav", "capture": "capture.wav"},
  "fallbacks": {"check": "move"}
}
```

The sound section of the shared Settings page includes enable, theme, volume, manual history, hypothetical move, variation, result and low-time controls plus **Preview sound**. Changes are written to NVDA's user configuration immediately and are shared by existing and new workspaces. Custom pack files are not copied, imported or included in diagnostic logs or releases.

## Verification limits

Unit tests use fake NVDA players and temporary WAV packs. The real NVDA audio path, audible quality alongside speech, native slider/checkbox labels, and installation/unload behavior must be checked in a running NVDA build; see [the acceptance checklist](nvda_accessibility_test_checklist.md).
