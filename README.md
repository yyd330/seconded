**English** · [简体中文](README.zh-CN.md) · [繁體中文](README.zh-TW.md) · [Español](README.es.md)

<div align="center">

# Seconded

**Every decision, seconded.**
A fully-local, web-based meeting assistant: live subtitles, a diarized transcript,
and an AI summary — with no cloud anywhere in the pipeline.

[![Tests](https://github.com/yyd330/seconded/actions/workflows/tests.yml/badge.svg)](https://github.com/yyd330/seconded/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/yyd330/seconded)](https://github.com/yyd330/seconded/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.10%20%E2%80%93%203.13-blue)
![Platform](https://img.shields.io/badge/platform-macOS%20·%20Linux%20·%20Windows-lightgrey)

![Seconded — record live or upload a recording](docs/screenshot-main.png)

</div>

Capture audio from any device in the browser (or upload a recording), watch
**live subtitles** on a web page, then get a **diarized transcript + AI summary**
in the language of the meeting. ASR runs on your machine (CPU, or the Apple
Silicon GPU when present) and summarization uses your own local LLM — any
OpenAI-compatible API, or one Seconded brings up for you.

| | |
|:--|:--|
| 🎙 **Live subtitles** | real transcription, not a preview — streaming partials + a Whisper commit lane |
| 🌐 **Live translation + dubbed voice** | 19 targets at once, translated and voiced per-device on the same local LLM |
| ⛪ **Room scenarios** | start pages for meetings, church services, classes — QR join, per-language caption screens |
| 👥 **Diarization** | silero VAD + ECAPA-TDNN embeddings, speaker count estimated automatically |
| 🧾 **7 summary templates** | decisions, owners and action items; re-summarize with another template anytime |
| 🔒 **Local by construction** | no cloud calls; audio, transcripts and summaries never leave the machine |
| 🖥 **Runs anywhere** | macOS / Linux / Windows server; any browser is a client — no per-device install |

<div align="center">
<img src="docs/screenshot-summary.png" alt="Rendered summary with decisions and action items" width="720">
</div>

## Quick start

```bash
git clone https://github.com/yyd330/seconded && cd seconded
./seconded            # macOS / Linux  — first run: guided setup, then it starts
```
```powershell
.\seconded.ps1        # Windows  — same thing (ExecutionPolicy Bypass -File .\seconded.ps1)
```

Requires **Python 3.10–3.13** (3.12 recommended) and `ffmpeg` on PATH for
video/audio upload. The first run creates `.venv`, installs dependencies, then a
short wizard picks a model tier for your hardware, **finds your local LLM**
(LM Studio / Ollama / llama-server — and if there is none, offers to bring its
own), asks about HTTPS + an access token (both stay off unless you say yes),
and starts the server:

```
  This computer : http://localhost:8765      ← the web UI; the mic works here
  Other devices : http://192.168.1.88:8765   ← open this on a phone/laptop
```

The first start then downloads that tier's models from Hugging Face — one-time,
roughly 4 GB (minimum) up to 16 GB+ (best), with per-file progress in the
console and on the UI status line. If a download ever stalls on a connected
machine, `seconded doctor` names the fix
([Troubleshooting](docs/TROUBLESHOOTING.md#setup--startup)).

After that, `./seconded launch -d` starts it in the background anytime
(`seconded status` / `stop` / `--reconfigure`; `seconded doctor` answers "why
won't it start?" in one table). Prefer it by hand? `./setup.sh`, then
`python server.py --file samples/sample_meeting_mixed.wav` runs the whole
pipeline on the bundled sample. Every wizard setting is just a flag/env — see
[Server flags](#server-flags-serverpy).

> [!TIP]
> Want a global `seconded` command? `pipx install -e .` (or `pip install -e .`).

---

**Contents:** [How it works](#how-it-works) · [Platform & browsers](#platform--browser-support) · [Live workflow](#live-meeting-workflow) · [Model tiers](#model-tiers) · [Streaming live transcript](#streaming-live-transcript) · [Translation & dubbing](#translated-text--dubbed-voice) · [Voice profiles](#voice-profiles--consent) · [Server flags](#server-flags-serverpy) · [Performance](#performance) · [Security](#security) · [Files](#files)

## How it works

```mermaid
flowchart LR
    MIC["🎙 Browser mic (or upload)"] --> ASR["ASR<br/>Qwen3-ASR / faster-whisper"]
    ASR --> LIVE["Live subtitles<br/>SSE · partials + commits"]
    ASR --> DIAR["Diarization<br/>silero + ECAPA-TDNN"]
    DIAR --> SUM["AI summary<br/>any OpenAI-compatible LLM"]
    LIVE --> TR["Live translation<br/>+ dubbed voice"]
    SUM --> OUT["Downloads<br/>md · pdf · vtt · wav"]
```

Everything below the arrows runs on your machine — the browser is the only
client, and your own LLM the only inference backend.

- **Capture:** browser mic (`getUserMedia` — over HTTPS from other devices, or
  plain HTTP on `localhost`); optionally *mic + system audio*
  mixed in-browser via screen share (Chrome 141+). Or upload any audio/video file.
- **ASR (pluggable):** default **Qwen3-ASR 1.7B**, on the Apple Silicon GPU (MPS)
  when available, else CPU (~5 GB RAM; multilingual, word timestamps via
  ForcedAligner) — never fights a discrete GPU. Alternative backend:
  **faster-whisper** (any Whisper/CT2 model: `large-v3`, `distil-*`, quantized repos).
  Transcription runs **incrementally during the meeting** and live subtitles are
  real transcription (the streaming lane commits each utterance with a Whisper
  commit model; the ~45 s block fallback transcribes each block once), so after
  a long meeting you wait only for the tail + diarization + summary, not the
  whole recording.
- **Diarization:** silero voice-activity gating + SpeechBrain ECAPA-TDNN multilingual
  speaker embeddings + clustering with automatic speaker-count estimation
  (non-fatal; falls back to a single speaker).
- **Summary (pluggable):** any **OpenAI-compatible local API** (LM Studio, llama.cpp,
  vLLM, Ollama's `/v1`, ...). Written in the dominant spoken language
  (20+ languages; see [Languages](#languages)).
- **Live translation (optional):** press **🌐 Start translating** during a live
  session and each finished transcript block is translated to the language *you*
  pick (19 targets; spoken language auto-detected or set manually) on the same
  local LLM backend — no cloud. Every participant translates on their own device;
  an optional **voice** toggle reads translations aloud with your browser's
  offline speech synthesis. Finished meetings can also be translated in full
  from their session view.

## Platform & browser support
| | Mic capture | System audio (meeting sound) | Upload files |
|---|---|---|---|
| **macOS + Chrome 141+** | ✅ HTTPS · localhost HTTP | ✅ screen share with "share tab/computer audio" | ✅ any browser |
| **Windows + Chrome/Edge** | ✅ HTTPS · localhost HTTP | ✅ whole-screen share (tick "share audio") | ✅ any browser |
| **Safari / Firefox (any OS)** | ✅ HTTPS | ❌ not supported by the browser — use BlackHole workaround or upload | ✅ any browser |
| **iPhone / iPad (Safari)** | ✅ HTTPS | ❌ — record with voice memos, then upload from the phone | ✅ any browser |
| **Android** | ✅ Chrome/Firefox over HTTPS | ❌ — same: record + upload | ✅ any browser |

Notes:
- Browsers only allow microphone capture in a **secure context**: HTTPS or
  `localhost`. Seconded therefore serves **plain HTTP by default** — enough for
  everything, the mic included, *on the machine that runs the server*
  (`http://localhost:8765`). For the mic on **other devices**, pick one:
  1. **HTTPS** — say yes in the wizard or pass `--https-port 8766`; the server
     then runs HTTP `:8765` + HTTPS `:8766`. The certificate needs no Windows
     prerequisites (mkcert or openssl if installed, otherwise a built-in
     pure-Python self-signed cert), and HTTPS trouble can never stop the
     server — it just continues HTTP-only. `/rootca` serves the certificate a
     device installs once to skip the browser warning (with
     [mkcert](https://github.com/FiloSottile/mkcert) on the server, that is a
     shared local CA: `brew install mkcert && mkcert -install` /
     `winget install mkcert`).
  2. **No certificates at all** — on the client, add `http://<server-ip>:8765`
     to `chrome://flags/#unsafely-treat-insecure-origin-as-secure` and relaunch
     the browser; Chrome/Edge then allow the mic over plain HTTP. Trusted LANs
     only.
- "System audio" means capturing what you *hear* in Zoom/Meet/etc. so both sides of the
  conversation end up in one recording. Only recent Chrome can do it on Mac (141+); Safari
  and Firefox cannot, on any platform.

## Files

Core pipeline, in rough call order:

| Module | Responsibility |
|---|---|
| `server.py` | Flask server: SSE live subtitles, stream ingest, ffmpeg upload, final pass, translation + dubbing orchestration, per-session downloads (md/pdf/vtt/wav) |
| `asr_engine.py` | pluggable ASR: `qwen` (Qwen3-ASR + ForcedAligner) or `faster-whisper`; long-audio chunking with timestamp merge |
| `live.py` | streaming live lane: energy-VAD, two-speed partials + commit, online speaker centroids, utterance log |
| `diarize.py` | diarization (ECAPA-TDNN + sklearn clustering; `resemblyzer` fallback) + the per-utterance embedder the live tracker shares |
| `summarize.py` | summary for any OpenAI-compatible backend: 7 templates (+1 hidden alias), language detection & output rules |
| `translate.py` `translator.py` | resident streaming translation + `llama-server` bring-up for a GGUF |
| `tts.py` `voices.py` | server-side dubbing (Kokoro/sherpa/http) + enrolled voice profiles with consent records |
| `report.py` | Markdown / PDF / VTT rendering (CJK-safe fonts) |

Supporting modules:

| Module | Responsibility |
|---|---|
| `cli.py` | the `seconded` command — guided setup, profiles, launch/stop/status, `doctor` (stdlib-only, so it can diagnose a broken install) |
| `tiers.py` | model bundles per hardware tier + hardware auto-detection; generates `NOTICES.md` |
| `llm_setup.py` | never-skip LLM slot: adopt a local server, else install llama.cpp (sha256-verified) + the tier GGUF and run a resident `llama-server` |
| `static/` | no-build vanilla-JS web UI (dark theme); strings in `i18n.js` (en / zh / zh-TW / es) |
| `tests/` | unit tests, no models needed (11 files); `test_smoke.py` hits a running server |

## Always-on service (optional)

**Linux (systemd):** run `seconded.service` as a systemd user service to keep the
server always available on your LAN:
```bash
# from the repo clone: point the unit at YOUR path and install it
sed "s|/PATH/TO/seconded|$PWD|" seconded.service > ~/.config/systemd/user/seconded.service
systemctl --user daemon-reload && systemctl --user enable --now seconded
systemctl --user status seconded     # check
journalctl --user -u seconded -f     # logs
systemctl --user restart seconded    # after code changes
```
Headless boxes: make sure `ffmpeg` is on the default PATH
(`/usr/local/bin:/usr/bin:/bin`) — HTTPS needs no binary at all (built-in
self-signed fallback; mkcert/openssl only buy a trusted CA).
Enable linger (`loginctl enable-linger $USER`) so it starts at boot and auto-restarts on crash.

**macOS (launchd):** `com.seconded.server.plist` is the launchd counterpart — replace
`/PATH/TO/seconded`, copy it to `~/Library/LaunchAgents/`, then
`launchctl bootstrap gui/$HOME ~/Library/LaunchAgents/com.seconded.server.plist`
(starts at login, relaunches on crash). Skip this step unless you actually want
always-on: a KeepAlive agent deliberately survives `kill`. When you do want it
down, `seconded stop` boots the agent out and stops the server in one step (or
`launchctl bootout gui/$HOME/com.seconded.server`). Point a second LaunchAgent at
your `llama-server` so the LLM comes up too, or use LM Studio/Ollama's own
"start at login".

## Live meeting workflow
Open **http://\<server-ip\>:8765/** in a browser — Mac, phone, or laptop (or
the `https://…:8766/` URL if you enabled HTTPS; the mic on a *non*-localhost
device needs it — see [Platform & browsers](#platform--browser-support)).

### One-time per device: stop the "security risk" warning (recommended)
If you enabled HTTPS: open `https://<ip>:8766/rootca` in the same browser — it
downloads the certificate this server signs with (the mkcert local CA when
installed, else the server's own self-signed certificate). Add it to your
trusted store once and the browser shows no warning afterwards:
1. Download it from `https://<ip>:8766/rootca`.
2. Add it to your trusted store:
   - **macOS:** double-click → Keychain Access → *Trust* → *Always Trust*.
   - **Windows:** Certificates → *Trusted Root Certification Authorities* → Import.
   - **Android/iOS:** install the cert, then enable it (Settings → Security).
3. Reload `https://<ip>:8766/` — the warning is gone.

(Otherwise just accept the self-signed warning once per device; mic capture still works.)

### Capture options
- **🎙 Mic** — your microphone only (room mic / phone). A banner offers **"Allow
  microphone"** up front (browsers never auto-grant); the 🎚 meter confirms live level.
- **🎙+🔊 Mic & meeting audio** — captures *both* your voice and the meeting's sound in one
  recording: choose Entire screen (tick *"share computer/tab audio"*) or pick the Zoom tab
  directly. Mixed into a single stream — both sides of the conversation, no extra setup.
- **＋ Add meeting audio** — add system/tab audio to a running Mic-only session mid-meeting.

### Safari/Firefox workaround: BlackHole (macOS)
If your browser can't share system audio, route mic + system sound through macOS virtual
devices so one input already contains both — then plain **🎙 Mic** is all you need:
1. Install [BlackHole](https://github.com/ExistentialAudio/BlackHole): `brew install --cask blackhole-2ch`.
2. In **Audio MIDI Setup**: create a *Multi-Output Device* (Built-in Output + BlackHole 2ch)
   and set it as system output; then an *Aggregate Device* with your microphone input +
   BlackHole 2ch input.
3. Pick the Aggregate device in the web UI's mic dropdown, start with **🎙 Mic**.

> While Multi-Output is active you'll hear yourself through speakers (normal); use headphones
> if feedback becomes an issue. Simplest alternative: record separately and upload afterwards.

### Running a meeting
1. Optionally set a session name; pick your input device.
2. Start with one of the capture buttons above.
3. When done, **End & summarize**: the tail of the ASR (most was transcribed during
   the meeting), diarization, then the LLM summary.
4. Download buttons appear — each content type (Notes / Transcript / Summary) as
   **Markdown or PDF**, plus VTT and Audio WAV.

### Languages
The web interface itself is available in **English, 简体中文, 繁體中文 and Español** —
it follows your browser language automatically and can be switched anytime with the
🌐 selector at the bottom of the sidebar (the choice is remembered per browser).

The transcript keeps whatever language(s) were spoken — the ASR backend detects them per
pass, so a mixed English/Chinese meeting comes out with both in place. The summary is
written in the *dominant* spoken language: the ASR-detected language is honored when
recognized (20+ languages), with script-based detection as fallback. Chinese gets a
hand-tuned section skeleton; other languages get the same structure translated.

## Uploading a recording
No live capture needed: open **http://\<server-ip\>:8765/** and drop a file onto the
**"Upload recording"** card (or click to browse).
Any audio (`.mp3`, `.m4a`, `.wav`, `.webm`…) or video (`.mkv`, `.avi`, `.mov`) works — ffmpeg
extracts the audio track, then the same pipeline runs. Typical phone workflow: record with
voice memos during the meeting, upload from the same phone afterwards.

## Sessions & history
The web UI keeps a sidebar of sessions — current live work on top, everything completed below.
- Each finished session is saved to `~/.local/share/seconded/meetings/<timestamp>/`
  (configurable via `MEETINGS_OUTPUT_DIR`) with a `meta.json`, so it survives restarts
  and can be re-downloaded anytime.
- **New session (discard current)** abandons an in-progress session without the final pass;
  completed sessions are never touched.
- **Rename / delete:** each History row has ✎ (rename) and 🗑 (delete). Delete asks for
  confirmation and permanently removes all of that session's files; the currently active
  session can't be deleted.
- **Auto-naming:** if you didn't type a session name, the server names it from the first
  sentence of the summary once that finishes.
- **Stop & discard:** while processing (banner shows *Processing…*), a red **✕ Stop & discard**
  button appears in the banner — it aborts the run at its next checkpoint and saves nothing.
- Reports (transcript/summary, MD or PDF) include a footer note with per-stage processing
  times (transcription / speaker separation / summary) and which models were used.

## Summary templates

The **Summary settings** card picks the summary structure — one per meeting type:

| Template | Structure |
|---|---|
| **Action-focused** *(default)* | decisions, action items with owners, blockers |
| **Executive brief** | TL;DR for leadership: outcome, results, risks, decisions needed |
| **Detailed minutes** | full record: topics, decisions with rationale, parking lot |
| **Discussion group** | book club / study group / round table: material, key points, questions & where they landed, contributions, takeaways, follow-ups |
| **Lecture / webinar / talk** | mostly one speaker: outline of key points, examples, Q&A, resources mentioned |
| **Sermon / talk for a congregation** | one speaker to a room: the Scripture & quotations read faithfully, the message's core, application, and moments worth repeating |
| **Interview** | candidate / guest / user research: topics & answers in the subject's own terms, notable quotes, observations, follow-ups |
| **Retrospective / review** | what went well, what didn't, root causes, improvement actions mapped to the problems they fix |

Pick a summary length (short, medium, long) and a **summary language** (auto-detect —
the meeting's own language — or force English, 中文, 日本語 …). Each session remembers
which template, length and language produced its summary. Click **↻ Regenerate summary**
on any finished session (current or in History) to re-run with another template — no
re-transcription.

## Server flags (`server.py`)
| Flag | Behavior | When to use |
|---|---|---|
| *(default)* | live subtitles + incremental transcription during the meeting | normal use — shortest wait after the meeting |
| `--no-incremental` | no work during the meeting; transcribe everything after it ends | weak/loaded CPU during the meeting |
| `--no-live` | no live subtitles and no incremental work; only the final pass at end | saves all CPU during the meeting |
| `--file X.wav` | run the pipeline on a local file and exit | testing |
| `--port N` | HTTP port | default: `8765` |
| `--https-port N` | also serve HTTPS on N — **off by default**; only mic capture on *other* devices needs it (cert auto-created; HTTPS failure degrades to HTTP-only) | e.g. `8766`; logs the LAN URL |
| `--asr-backend qwen\|faster-whisper` | choose the ASR backend | default: `qwen` |
| `--asr-model ID` | HF repo id or local dir for the chosen backend | e.g. `deepdml/faster-whisper-large-v3-turbo-ct2` |
| `--asr-aligner ID\|none` | qwen backend: forced aligner for word timestamps | `none` = no word timestamps |
| `--asr-device cpu\|cuda\|mps` | ASR execution device | default: `auto` — Apple Silicon GPU (MPS) when available, else CPU |
| `--summary-url URL` | OpenAI-compatible chat-completions URL | e.g. `http://localhost:1234/v1/chat/completions` |
| `--summary-model NAME` | model name the summary backend expects | any loaded model |
| `--tier off\|auto\|minimum\|balanced\|best` | apply a model bundle tier (see [Model tiers](#model-tiers)) | default: `off` (per-flag models) |
| `--live-backend off\|auto\|hybrid\|sherpa\|whisper-live\|fake\|qwen\|faster-whisper` | live transcript lane (see [Streaming live transcript](#streaming-live-transcript)) | default: `auto` = best lane this machine can run (`hybrid` → `whisper-live` → `sherpa`) |
| `--live-model DIR\|REPO` | streaming (partial) model for the live lane | default: streaming zipformer zh-en |
| `--live-commit-model ID` | faster-whisper model producing the **committed** live text — what translation/dubbing build on | default: `Systran/faster-whisper-small`; tiers scale it (base / small / large-v3-turbo) |
| `--tts-backend off\|auto\|sherpa\|http\|fake` | server-side dubbed voice for translations (see [Translated text + dubbed voice](#translated-text--dubbed-voice)) | default: `auto` = Kokoro zh+en voice (one-time download on first use) |
| `--tts-model DIR` / `--tts-url URL` | sherpa TTS model dir / OpenAI-compatible speech endpoint | per chosen backend |
| `--llm-url URL` + `--llm-model NAME` | translation slot on its own OpenAI-compatible server | defaults to the summary backend |
| `--llm-launch GGUF [--llm-port N]` | start a resident llama-server for the translation slot | needs the `llama-server` binary |
| `--llm-install auto\|off` | never-skip LLM slot: with nothing configured **and** nothing found on the local ports, adopt a local server, else auto-install llama.cpp + the tier's GGUF and run it (see [Model tiers](#model-tiers)) | default: `auto`; `off` = require an explicit endpoint; no implicit fallback |
| `--auth-token TOKEN` | require this token on every request (see [Security](#security)) | unset = no auth (default) |
| `--diar-backend ecapa\|resemblyzer` | speaker-embedding backend | default: `ecapa` (multilingual; resemblyzer needs a manual git install) |

Equivalent env vars (same defaults): `ASR_BACKEND`, `ASR_MODEL`, `ASR_ALIGNER`,
`ASR_DEVICE`, `SUMMARY_API_URL`, `SUMMARY_MODEL`, `SUMMARY_TIMEOUT`,
`SUMMARY_LOAD_WAIT`, `SUMMARY_RETRIES`, `SUMMARIZE_TIMEOUT`,
`SUMMARIZE_MAX_TOKENS`, `SUMMARIZE_MAX_CHARS`, `SECONDED_TOKEN`, `SECONDED_TIER`,
`SECONDED_LIVE_BACKEND`, `LIVE_ASR_MODEL`, `LIVE_COMMIT_MODEL`,
`LIVE_ASR_LANGUAGE`, `SECONDED_TTS_BACKEND`,
`SECONDED_TTS_MODEL`, `SECONDED_TTS_URL`, `SECONDED_TTS_VOICE`, `SECONDED_LLM_URL`,
`SECONDED_LLM_MODEL`, `LLM_MODEL_PATH`, `LLM_PORT`, `SECONDED_LLM_INSTALL`,
`TRANSLATE_TIMEOUT`, `TRANSLATE_MAX_TOKENS`, `TRANSLATE_MAX_CONCURRENCY`,
`SECONDED_VOICES_DIR`, `SECONDED_VOICE_MATCH`, `DIAR_BACKEND`,
`MEETINGS_OUTPUT_DIR`, `SECONDED_LLM_CTX`, `SECONDED_CACHE_DIR`
(+ upstream `HF_ENDPOINT`/`HTTPS_PROXY`, honored by all model downloads).
(`LM_STUDIO_URL` / `LM_STUDIO_MODEL` / `LM_STUDIO_TIMEOUT` / `LM_STUDIO_BIN` still
work as legacy aliases.)

### Choosing models — examples
```bash
# Default: Qwen3-ASR 1.7B (device auto: Apple Silicon GPU / CPU) + local LLM on port 8080
python server.py

# Whisper large-v3 via faster-whisper, summary from LM Studio's 14B
python server.py --asr-backend faster-whisper --asr-model large-v3 \
    --summary-url http://localhost:1234/v1/chat/completions \
    --summary-model qwen3-14b

# Small quantized whisper for a weak CPU, timestamps off
python server.py --asr-backend faster-whisper \
    --asr-model deepdml/faster-whisper-large-v3-turbo-ct2
```
Summary backends: point `--summary-url` at **any** OpenAI-compatible server —
LM Studio (`:1234`), llama.cpp server, vLLM, Ollama (`/v1`), etc. When
pointed at LM Studio (port 1234) the pinned model is auto-loaded via `lms`;
other backends must already have the model resident (a clear error is raised
if not). **And with nothing configured at all, nothing gets skipped:** the
server discovers a local LM Studio/Ollama/llama-server and adopts it, or
installs llama.cpp + the tier's GGUF once (first launch, `--llm-install off`
to disable) and keeps a resident `llama-server` for the whole run — the
summarizer and live translation never silently sit out. Reasoning models are
handled: `reasoning_content` is used when `content` comes back empty.

## Feature deep-dives

_How the pipeline above behaves during a live meeting. Every stage is independently
switchable — see [Server flags](#server-flags-serverpy) for the knobs._

## Model tiers

Three hardware-scaled
model bundles — ⚡ Minimum (~4 GB), ⚖️ Balanced (~7 GB,
recommended), 👑 Best (16 GB+/GPU) — are registered in `tiers.py`, together with
their license bookkeeping (`NOTICES.md`, regenerate with `python tiers.py`).
Startup probes RAM/GPU/cores and logs the suggested tier; `GET /api/tiers`
serves the whole registry + detection as JSON.

```bash
python server.py --tier auto        # apply the bundle detected for this machine
python server.py --tier balanced    # or pin one explicitly (env SECONDED_TIER)
```

Today a tier applies slots whose backend is already wired — the post-meeting
ASR slot (`Qwen3-ASR-0.6B` on Balanced, `1.7B` on Best), the live lane's
**commit model** (whisper base / small / large-v3-turbo; see *Streaming live
transcript*), whose lane choice stays `auto` (best available here), and the
**LLM slot**: with no endpoint configured or discovered, the tier's GGUF
(`Qwen3.5-2B/4B/9B` Q4_K_M, Apache-2.0) plus a MIT-licensed llama.cpp runtime
auto-install on first launch and serve summary + translation (`llm_setup.py`,
`GET /api/state → models.llm_setup` for progress, `--llm-install off` to
disable). An explicit `--asr-model` / `ASR_MODEL` or `--live-backend` always
wins; the voice slot is wired through `--tts-backend` (see *Dubbed voice*) —
its bundled *alternatives* stay *(pending)* until the installer ships them.

## Realtime mode (on by default)

With the two optional packages installed, a live meeting runs **fully
real-time end to end** — no flags needed:

```bash
pip install sherpa-onnx     # streaming ASR (+ the TTS voice model)
```

| Stage (after a speaker finishes a sentence) | Model | Latency (M2 Pro class) |
|---|---|---|
| utterance commit (VAD) | energy gate, hysteresis | ≈0.5 s |
| streaming partials (while talking) | streaming zipformer zh+en | nearly instant |
| committed utterance text | tier's whisper commit model (base/small/large-v3-turbo, MPS on Apple Silicon) | measured **≈0.9 s** (Balanced) |
| translated text (per sentence, streamed) | your LLM slot (llama.cpp/LM Studio) | +0.5–1.5 s |
| dubbed audio clip served | Kokoro int8 zh+en | +1–1.6 s |
| **first translated sentence + first audio** | | **≈2.5–3.5 s** ✅ ≤5 s |

Every stage is independently switchable (`--live-backend off`,
`--tts-backend off`) and degrades gracefully: without `sherpa-onnx` the live
lane keeps running as `whisper-live` (dedicated utterance commits, no
partials), without `faster-whisper` the streaming model commits itself, and
only without both packages does the classic ~45 s block lane remain — without
a dubbing voice browsers fall back to `speechSynthesis`. All tiers run the
same live lane and differ in commit-model size — see *Model tiers*.

## Streaming live transcript

The live lane is
**two-speed**, because a fast partial and an accurate
committed sentence are different jobs:

* an event-driven VAD commits each utterance ~0.5 s after the speaker stops;
* the streaming zipformer paints word-by-word **partials** while people talk;
* a stronger multilingual **commit model** (`--live-commit-model`, default
  `Systran/faster-whisper-small`; on Apple Silicon it runs on the MPS GPU)
  re-listens to every finished utterance, and **its text is what gets
  committed** — the utterance log, the live translation and the dubbing never
  see the streaming model's weak output;
* that committed text is also **language-stable**: long clips let whisper
  detect the language (code-switching meetings follow the speaker), short
  clips ride the last confident detection, `LIVE_ASR_LANGUAGE` hard-pins.
  Partial rendering is gated off when the meeting language is outside the
  zh+en streaming model's coverage — a Spanish meeting gets real Spanish
  lines from the commit lane instead of zh+en noise scrolling by;
* committed fragments are **coalesced back into whole sentences** before
  they reach the translator (the VAD's 0.5 s cuts never get translated or
  dubbed alone — that was how live dubbing drifted into nonsense);
* an online speaker tracker labels each utterance immediately (no
  post-meeting wait for live labels); committed lines stream to the UI as
  `utterance` events.

The accurate post-meeting pass (Qwen3-ASR on GPU) is unchanged and replaces
the live transcript at the end, with the live log kept next to it as
`utterances.jsonl`.

```bash
python server.py                       # realtime is on whenever the packages are installed
python server.py --live-backend fake   # scripted no-model demo of the live lane
python server.py --live-backend off    # classic ~45 s block subtitles instead
curl localhost:8765/api/live           # backend, detected language, utterance count, commit latency
```

`auto` (the default, and any tier with `--tier`) picks the best lane
available: `hybrid` (streaming partials + committed text) with both packages,
`whisper-live` (dedicated per-utterance whisper commits, no partials) with
only faster-whisper, `sherpa` (streaming model commits itself) with only
sherpa-onnx. `qwen`/`faster-whisper` reuse the final ASR per utterance (no
partials; shares the final model's lock); `sherpa` is the lightest path
(RTF ≈0.05 on CPU, zh+en). Measured on an Apple Silicon 12-core: hybrid commit
latency **≈0.9 s** after end-of-speech (Balanced tier, `avg_latency` on
`/api/live`). The final `live_transcript:` line and all downloads are
unaffected. Unit tests cover the pipeline with scripted backends.

## Translated text + dubbed voice

With the streaming pipeline on, **live translation switches to per-utterance
streaming** (no flag needed — start translating in the UI): a resident LLM
request per sentence (micro-utterances are coalesced into sentence units
first, so the interpreter never works on dangling fragments) carries the last
few source→target pairs as context (consistent names/terms), decodes with SSE
streaming, and splits sentences as they arrive. Each device gets the
translated text in its own target language via the usual `translation` UI
lane (`utterance_translated` events under the hood).

By default (`--tts-backend auto`) the translated sentences are **synthesized
on the server** — the zh+en Kokoro int8 voice downloads once on first use —
and streamed to every opted-in client (🔊 voice button) as short WAV clips,
no per-device model installs. Clients that never press the button produce no
audio at all and fall back to their browser's built-in voice, exactly as
before.

```bash
# translation slot on its own fast local server (custom / advanced):
python server.py --live-backend auto \
    --llm-url http://localhost:8081/v1/chat/completions --llm-model qwen3-4b
# ...or boot a GGUF right here (a llama-server binary is used — on PATH or
# the one the auto-installer put in ~/.cache/seconded/llama/):
python server.py --llm-launch ~/models/Qwen3.5-4B-Q4_K_M.gguf
# server-side voice (any OpenAI-compatible speech endpoint / sherpa model dir):
python server.py --tts-backend http --tts-url http://localhost:8880/v1/audio/speech
python server.py --tts-backend sherpa --tts-model ~/.cache/seconded/models/kokoro-int8
curl localhost:8765/api/tts        # TTS state; POST {"enabled": true} to dub
```

State of the tiers' latency budget (measured per machine): utterance commit
≈0.5 s (#2) + first translated sentence ≈0.5–1.5 s + first audio clip ≈1–1.6 s
(Kokoro int8 on CPU) → **end-to-end voice-to-dubbed-voice ≈2.5–3.5 s** on
Balanced-class hardware; `/api/live` and `GET /api/translate` (`streaming`)
report the running numbers.

### Several languages at once

A room does not have to pick one target: press **＋ Add language** to run
English **and** 한국어 **and** 中文 captions from the same speech. Each active
target gets its own resident streaming translator, so terminology stays
consistent within a language; per-target failures drop just that language
(the others keep running). The **Share…** dialog then shows one QR card per
language — a Korean attendee and an English attendee scan different codes and
each sees only their own language.

**Terminology hints** (the box under the language pickers) feed the same list
of names and terms to the translator *and* the summary, so "Pastor Wang" stays
"王牧师" everywhere. Edit them mid-session; new utterances pick the change up
immediately.

## Room scenarios + audience screens

Different rooms want different defaults. `/welcome` lists **scenarios** —
Meeting, Church service, Class, Interview — as one-tap cards; each is just a
preset of existing knobs (summary template, suggested language pair, session
name pattern, glossary). Picking one opens the console with the sermon/lecture
template already chosen and the likely translation pair offered as a one-click
chip. Scenarios **never** auto-start recording or translation — those stay
deliberate clicks. Add your own by dropping JSON in `~/.config/seconded/scenarios/`
(`GET /api/scenarios` documents the shape; a built-in id overrides it).

Two read-only views serve the room instead of the operator's console:

- **`/captions`** — a big, high-contrast projector/TV screen. One line at a
  time, huge type, screen wake-lock held. `?to=en` pins a language; `?src=1`
  shows the original.
- **`/watch`** — the phone join view. Scan → tap a language → captions, with
  optional dubbed audio (browser voice, or the server voice when dubbing is
  on). No typing, no login: the token is baked into the QR link.

**⏸ Pause** (or `POST /pause`) stops recording during a song, prayer or
break without ending the session — the audio stream keeps flowing but nothing
is written, so the transcript simply cuts, like stopping the tape. Caption
screens show a "Paused" chip; **▶ Resume** picks up instantly.

`GET /api/share` builds every join URL (token included when one is set) and
`/api/qr?text=…` renders a scannable QR (needs the optional `segno` extra:
`pip install segno`; without it the Share dialog just shows the links).

## Voice profiles + consent

**Hard rule: dubbing never clones a voice on the fly.** A session speaker's
dubbed sentences only ever use a *pre-enrolled* voice profile — the enrollment
recording (or an explicitly confirmed harvest from the person's own past
meeting) is stored as the consent artifact next to the voice embedding, and
an unenrolled speaker always falls back to the stock TTS voice (or silence).

Enroll from the UI (*Voice profiles* card: record a few seconds, or pick an
audio file — the consent checkbox is enforced server-side), or via the API:

```bash
curl -F name=ann -F consent=true -F file=@ann.wav localhost:8765/api/voices
curl localhost:8765/api/voices                 # list (never exposes embeddings)
curl -X DELETE localhost:8765/api/voices/ann   # remove clip+embedding+record
```

During a live session with diarization on, each utterance's speaker embedding
is compared against the profiles (cosine ≥ `SECONDED_VOICE_MATCH`, default
0.55); the first match binds that session's speaker to the profile's TTS
voice id for the rest of the meeting. Per-profile "live dubbing" can be
toggled off without deleting the profile. Profiles live under
`~/.local/share/seconded/voices/` (override: `SECONDED_VOICES_DIR`) — local,
never synced. Matching needs a speaker embedder on the server
(`speechbrain` or `resemblyzer`, same as post-meeting diarization).

## Performance

Measured on the default models; ASR device is `auto` (Apple Silicon GPU where present, else CPU).

| Step | Speed |
|---|---|
| Transcription (Qwen3-ASR 1.7B + aligner) | ~1.1× realtime on a 12-core CPU, **~5–6× faster than realtime on the Apple Silicon GPU (MPS, default there)** — and it runs **during** the meeting in 45 s blocks, so the post-meeting wait is only the unprocessed tail |
| Diarization | ~1 s per minute of audio |
| Summary (local 30B-class IQ4 model on GPU) | ~10–30 s for a typical meeting; scales with length |

An 84-minute meeting previously needed ~95 min of post-meeting transcription; with
incremental transcription the same meeting finishes seconds after the last block is
transcribed (plus diarization + summary). Long audio is auto-chunked into ≤45 s pieces —
Qwen3-ASR silently degrades past ~70 s in one call, so the qwen backend always splits
longer input at low-energy boundaries and merges word timestamps back to global time.
faster-whisper handles long audio natively (VAD-filtered, no splitting).

## Notes & known limits
- Live subtitles are real transcription, never a mock preview: on the block
  lane each block is transcribed once and reused by the final pass; on the
  streaming lane they are committed by the live commit model (a real Whisper —
  tier-scaled) and later replaced by the accurate post-meeting pass.
- Diarization quality depends on audio separation; overlapping speech can mislabel.
  Single-speaker meetings are trivially correct.
- The summarizer talks to the backend at `SUMMARY_API_URL` (see [Choosing models](#choosing-models--examples));
  with nothing configured it is auto-brought-up (local server adopted, else llama.cpp +
  tier GGUF installed once) unless `--llm-install off`. With installation disabled,
  summaries require an explicitly configured summary endpoint, and translation
  requires that endpoint or its own `--llm-url`. Neither uses an implicit endpoint.
- Models are cached in `~/.cache/huggingface/` after first download; auto-installed
  LLM pieces land in `~/.cache/seconded/models/llm/` (GGUF) and
  `~/.cache/seconded/llama/` (runtime) — delete either to reset. If first-run
  downloads stall on a connected machine, see
  [Troubleshooting](docs/TROUBLESHOOTING.md#setup--startup) — `HF_ENDPOINT`
  (mirror) and `HTTPS_PROXY` are honored by every download. Corporate TLS
  interception ("self-signed certificate in certificate chain") is trusted via
  the OS certificate store automatically; an explicit `SSL_CERT_FILE` always wins.
- Long-lived processes slowly grow memory in proportion to total audio transcribed
  (raw buffers held per session) — restart the server after many hours of continuous
  live capture; finished-meeting files on disk are unaffected.
- PDF export needs WeasyPrint's system libraries (Pango/Cairo); it's the one feature
  not supported out of the box on Windows. Markdown/VTT/txt downloads always work.

## Security

> [!IMPORTANT]
> Seconded runs **without authentication** on **plain HTTP** by default — on your
> own trusted LAN that's the point: open the page and record. If others can reach
> your network, enable a shared access token before exposing it (plain HTTP is
> unencrypted on the wire: for hostile networks prefer `--https-port` or a tunnel).

```bash
python server.py --auth-token "$(openssl rand -hex 16)"   # or: export SECONDED_TOKEN=***
```

With a token set, every request needs it: browsers get a styled login page (the cookie
persists 30 days); scripts can pass `X-Seconded-Token: ***`, `Authorization: Bearer …`,
or `?token=*** (for SSE). Wrong tokens get 401; comparisons are constant-time.
For systemd, add `Environment=SECONDED_TOKEN=...` to the service unit.

> [!WARNING]
> The server binds `0.0.0.0` (needed for other devices on your LAN). Even with a
> token, prefer tunneling (WireGuard, Tailscale) over port-forwarding to the internet.
> The self-signed root CA is generated per-install and never leaves your machine.

## Help & docs

[Troubleshooting](docs/TROUBLESHOOTING.md) · [Contributing](.github/CONTRIBUTING.md) ·
[Changelog](CHANGELOG.md) · [Security policy](SECURITY.md) ·
[Report a bug](https://github.com/yyd330/seconded/issues/new?template=bug_report.yml) ·
[Model licenses](NOTICES.md)

For AI tools and automated readers: [AGENTS.md](AGENTS.md) (technical reference) and
[`cli.py doctor`](docs/TROUBLESHOOTING.md) (live diagnostics — nothing leaves the machine).

## License
Seconded is licensed under the **MIT License** (see [LICENSE](LICENSE)).
You are free to use, copy, modify, merge, publish, distribute, sublicense,
and/or sell copies of the Software — including commercially — as long as the
original copyright notice and this permission notice stay included.
The bundled `samples/*.wav` files are synthetic (text-to-speech) audio
generated for this repository and are distributed under the same terms.
