# Changelog

All notable changes to Seconded are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [SemVer](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- Live translation latency & degenerate output: small models that slipped
  into hidden "thinking" mode or a repetition loop produced multi-second
  stalls, transcript blocks stuffed with repeated words, and stuttering
  dubbing. Thinking-off parameters now degrade one at a time (never both at
  once), each turn's token budget scales with its input, and the streaming
  translator cuts a degenerated stream at the first repeated sentence.
- `Ctrl-C` during `seconded launch` setup now cancels (exit 130) instead of
  silently answering every remaining question with its default.
- `seconded stop` (and Ctrl-C handling around it) now boots out an installed
  launchd KeepAlive agent first, so stopping actually stops the server.

## [1.0.0] — 2026-12-03

The real-time release: live subtitles ~0.5 s behind speech, translated text
and dubbed voice ≤5 s behind, on by default on every tier — plus the guided
launcher.

### Added
- **`seconded` command** (`cli.py` + `./seconded` / `seconded.ps1` bootstrap):
  guided first-run setup (hardware → tier, ports, HTTPS, **local-LLM
  autodetection**, access token), config profiles, `launch` / `stop` /
  `status` / `doctor`, background mode, `pip install -e .` for a global
  command.
- **Real-time lane** (issues #1–#3): event-VAD streaming ASR (sherpa-onnx
  streaming zipformer) — live transcript measured **+0.55 s** after speech;
  streaming translation (+2.34 s) and server-side Kokoro int8 zh+en dubbing
  (+4.87 s first clip). Default-on all tiers, playback opt-in per device.
- **Tiered model bundles** — `--tier auto|minimum|balanced|best` with
  hardware auto-detection, `GET /api/tiers`, `NOTICES.md` model-license
  registry.
- **Voice profiles** (issue #4): enroll with consent → dubbing in enrolled
  speakers' voices; online speaker→voice matching.
- Summary **language picker** (Auto + 9 languages, incl. new Traditional
  Chinese), 8 templates, 3 lengths — each session remembers its recipe;
  regenerate without re-transcribing.
- Apple-silicon (MPS) auto-device for ASR (~6× faster final pass).
- Regenerable demo samples (`samples/`), Chinese + mixed zh/en meetings with
  two distinct speakers.

### Fixed (highlights from the full review pass)
- `requirements.txt` did not install (nonexistent resemblyzer pin) — issue #5.
- Path traversal in voice-profile delete (could wipe the data dir); voice ids
  no longer recycled after deletion.
- SSE broadcast lock held across `yield` — one stalled client could stall all
  subtitles.
- Server was POSIX-only at import (SIGUSR1), HTTPS startup assumed openssl —
  Windows is now a first-class platform (PDF export aside).
- Summaries survived small-context LLM backends (400 → chunk-halving retry),
  and launched llama servers now default to 16 K ctx + GPU offload — issue #6.
- Final pass failures no longer leave sessions stuck in *finalizing*; dub
  clip files bounded and reclaimed; `meta.json` writes atomic.
- `mkcert -CAROOT` resolved per-OS for `/rootca`; mic-blocked UI message shows
  the real host/port.
- Shipped sample audio was unusable gibberish; replaced with real meetings.

### Notes
- Python 3.10–3.13; models download on first run; everything stays local.

## [0.x] — 2026-11 (pre-1.0 series)

- Core pipeline: browser capture (mic / mic+system audio), uploads,
  Qwen3-ASR/faster-whisper backends, ECAPA diarization, local-LLM summaries
  with templates, per-device live translation subtitles, meeting history,
  LAN pairing with HTTPS + access tokens, systemd unit, i18n (en/zh/zh-TW/es).

[Unreleased]: https://github.com/yyd330/seconded/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/yyd330/seconded/releases/tag/v1.0.0
