# Changelog

All notable changes to Seconded are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [SemVer](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Room scenarios + audience screens** — the same pipeline, dressed for the
  room it is in. A new start page (`/welcome`) offers one-tap scenario cards
  (Meeting · Church service · Class · Interview; `scenarios.py`), which are
  pure knob presets — summary template, suggested language pair, session-name
  pattern, glossary — and a user can add their own via
  `~/.config/seconded/scenarios/*.json`. **Church service** adds a *sermon*
  summary template (Scripture & quotations handled faithfully) and suggests a
  zh→en caption pair as a one-click chip — never auto-enabled. Two read-only
  views serve the room: `/captions` (projector: one huge line, wake-lock
  held, `?to=`/`?src=1`) and `/watch` (phone: scan QR → tap language →
  captions + optional dubbed voice, zero typing — `/api/share` bakes the
  token into every link and `/api/qr` renders it, via the optional `segno`
  extra). Translation is now **multi-target**: one room can run English,
  한국어 and 中文 captions at once (a streaming translator per target,
  per-target failure isolation, `?lang=` SSE filtering so a phone only
  receives its language), and dubbing follows a language (a new invariant:
  dubbing a target needs that translation running). **Terminology hints**
  (glossary) feed translator + summary together so names/terms stay
  consistent. **⏸ Pause / ▶ Resume** (`/pause` `/resume`) cut the recording
  during songs/prayers/breaks without ending the session. New tests:
  `tests/test_rooms.py`, `tests/test_scenarios.py`.
- Windows first-run reliability: `truststore` is now declared in
  `pyproject.toml` (it was only in `requirements.txt`, so `pip install -e .`
  skipped the OS-trust fix for TLS-intercepting networks); uploads print a
  clear "install ffmpeg" hint instead of `[WinError 2]`; and the CLI
  reconfigures stdout/stderr to UTF-8 so status glyphs don't crash a
  redirected `seconded doctor` on a cp1252 console.
- **The LLM slot never silently sits out.** With no `--summary-url`/`--llm-url`
  configured and nothing answering on the local ports, the server now brings
  its own LLM up in the background (`llm_setup.py`): it adopts any running
  LM Studio / Ollama / llama.cpp server, otherwise it installs the official
  prebuilt llama.cpp runtime for the platform (GitHub release, sha256
  verified) and downloads the active tier's GGUF (Qwen3.5 Q4_K_M: 2B
  Minimum / 4B Balanced / 9B Best, Apache-2.0), then runs a resident
  `llama-server` and wires the summary + translation slots to it. Progress
  rides the status line and `GET /api/state → models.llm_setup`; the wizard
  offers the same choice up front. Opt out per server
  (`--llm-install off` / `SECONDED_LLM_INSTALL`) or per profile
  (`llm_auto: false`). SIGTERM now tears the managed child down too.

### Changed
- **HTTPS is now opt-in; plain HTTP is the default everywhere.** Browsers only
  gate the microphone behind a *secure context* (HTTPS **or** `localhost`), so
  a plain-HTTP server already runs everything — including mic capture on the
  machine it runs on at `http://localhost:8765`. The setup wizard no longer
  enables HTTPS by default, and `--yes` / fresh profiles start HTTP-only; pass
  `--https-port` (or say yes in the wizard) to add HTTPS for microphone
  capture on *other* devices. Rationale: on a stock Windows machine the old
  code shelled out to `openssl`/`mkcert` before opening any socket and, finding
  neither, `raise SystemExit` — the whole server refused to boot over a
  certificate it never needed. Now HTTP comes up first, certificate creation
  is `mkcert → openssl → a built-in pure-Python self-signed cert` (the
  `cryptography` package, so no external binary), and any HTTPS failure just
  logs a warning and continues HTTP-only. `/rootca` now also serves the
  self-signed cert, and a changed LAN IP regenerates it instead of leaving a
  name-mismatch warning. For the mic on other devices *without* certificates,
  the README/Troubleshooting document a browser-flag path for Chrome/Edge.
- The four READMEs are now pure user documentation: issue-number links and
  work-in-progress mentions removed from their bodies (they stay in
  AGENTS.md / CHANGELOG, the internal readers). Quick starts state the
  first-start download sizes and where stalled downloads are diagnosed.
- **README redesign:** centered hero (tagline, badge row, screenshot), a
  highlights table, a Contents strip, a mermaid pipeline diagram, GitHub
  alerts for security, a Files table and a Summary-templates table; feature
  deep-dives promoted to top-level sections with clean anchor slugs (all
  in-page links verified). The hero was mirrored into the zh-CN/zh-TW/es
  READMEs.
- All eight README screenshots re-captured from the current UI (2× scale,
  localized per language; sessions in view are the bundled sample meetings).
- **Docs audit (this pass):** every README claim re-verified against the
  code — the ASR default is now described correctly (MPS on Apple Silicon,
  not "on CPU"), the localized READMEs (zh-CN/zh-TW/es) caught up with the
  live lane, tiers, auto-installed LLM, launchd and the full flags/env
  tables, `AGENTS.md`'s endpoint map now names the routes that actually
  exist (`/ingest`, `/end`, `/history/…`, not `/audio`/`/stop`/`/meeting/`),
  and the env-var lists gained the vars the code has always read
  (`TRANSLATE_*`, `SUMMARIZE_TIMEOUT`, `SUMMARY_LOAD_WAIT/RETRIES`,
  `SECONDED_TTS_VOICE`, `SECONDED_CACHE_DIR`, `LM_STUDIO_BIN`). Dead code
  swept: unused `_read_wav` (voices.py), redundant `global` declarations
  (translate.py), stale back-compat comments (asr_engine.py).
- **Live transcript quality (issue #2 live-quality review): the live lane is
  now two-speed (`hybrid`, the new default).** The 2023 streaming zipformer
  now only paints the fast partials; a per-tier multilingual Whisper commit
  lane (faster-whisper base / small / large-v3-turbo; MPS on Apple Silicon,
  where CT2 int8 is slower than float) re-listens to every finished utterance
  and produces the committed text that the utterance log, the live
  translation and the dubbing build on. Committed utterances arrive ≈0.9 s
  after end-of-speech (measured, Balanced), with punctuation and stable
  language detection — meetings in any Whisper language stop turning to
  zh+en noise. All tiers run the same lane and scale only the commit model
  (`--live-commit-model` / `LIVE_COMMIT_MODEL`).
- Live translation now receives **whole sentences**: `UtteranceGrouper`
  coalesces VAD micro-fragments (cuts at ~0.5 s pauses) before the
  interpreter model sees them, which is what had been making the dubbed
  voice drift into nonsense.
- Availability ladder for `--live-backend auto`: hybrid → `whisper-live`
  (dedicated per-utterance whisper commits, no partials) → sherpa streaming →
  classic ~45 s block lane — instead of sherpa-or-nothing.
- Off-language partials are gated off once the commit lane detects a language
  outside the zh+en streaming model's coverage; the interpreter prompt no
  longer lets small models "finish" the speaker's sentence.
- `live.py` backends registry gains `hybrid` and `whisper-live`;
  `GET /api/live` reports the detected `language`.

### Fixed
- **Downloads behind a TLS-intercepting network (the Windows follow-up:
  `SSL: CERTIFICATE_VERIFY_FAILED … self-signed certificate in certificate
  chain` + endless `Retrying in 5s` for `us.aws.cdn.hf.co`).** Corporate/school
  proxies re-sign HTTPS with their own root CA — the OS trusts it (browsers
  work) but certifi never does, so every `huggingface_hub` download died on
  verification. All downloads now verify through the OS certificate store
  (`truststore`, wired surgically into urllib3's context factory so Seconded's
  own HTTPS serving and `verify=False` semantics are untouched); an explicit
  `SSL_CERT_FILE`/`REQUESTS_CA_BUNDLE` still wins, certificate failures carry
  a targeted fix message, `seconded doctor` checks the model sources through
  the real download stack, and the `seconded`/`seconded.ps1` probes backfill
  the new dependency on existing installs.
- The background LLM-setup statuses (`local LLM setup — …`, `LLM ready — …`,
  `LLM setup failed: …`) were the only status lines the UI showed untranslated;
  they now ride the `STATUS_PATTERNS` table (zh / zh-TW / es).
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
