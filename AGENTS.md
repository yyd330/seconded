# AGENTS.md — technical reference for AI tools & automated readers

Seconded is a **fully-local** meeting assistant: browser capture → local ASR
→ diarization → LLM summary, all on the user's machine. This file is a dense
map; prose lives in README.md (English) and docs/.

## Facts that must not change

- **No cloud calls.** The only network traffic is (a) the user's own
  OpenAI-compatible LLM endpoint, (b) first-run model downloads from
  Hugging Face — plus the llama.cpp runtime binary from GitHub releases when
  the LLM slot auto-sets itself up (`--llm-install off` disables), (c) the LAN
  between the server and the user's own devices.
- **Enrollment is consent.** Dubbing can only use voice profiles created
  with an explicit consent checkbox (`voices.py`, `dubbable_profiles()`).
- `cli.py` is **stdlib-only** (runs before/in spite of a broken install).
- Unit tests run with just `flask requests numpy soundfile pytest` — never
  import torch/speechbrain at module top level in files tests import.
- Python floor: 3.10 (CI runs 3.10–3.13). Every `.py` keeps the MIT header.

## Run it

```bash
./seconded                      # bootstrap venv + guided setup + launch
python server.py --port 8765 --https-port 8766 [--tier auto] \
    [--summary-url URL --summary-model NAME] [--auth-token T] \
    [--file sample.wav]         # --file: run pipeline on a file, no UI needed
python -m pytest tests/ -q      # full unit suite, no models
python cli.py doctor            # environment diagnostics
```

## Module map

| Module | Responsibility |
|---|---|
| `server.py` | Flask routes, SSE (`/events`), session state machine (`idle→live→finalizing→done`, transitions guarded by `_xfer`), upload+ffmpeg, final pass orchestration, opt-in HTTPS boot (cert chain: mkcert → openssl → pure-Python self-signed; any failure = HTTP-only, never fatal), auth token gate |
| `cli.py` | `seconded launch/stop/status/doctor`, profiles → server flags |
| `asr_engine.py` | offline ASR abstraction: `qwen` (Qwen3-ASR+ForcedAligner) / `faster-whisper`; long-audio chunking ≤45 s with timestamp merge |
| `live.py` | streaming lane: VAD micro-segments → hybrid two-speed ASR (sherpa zipformer partials + faster-whisper commit lane; falls back to whisper-live/sherpa), online speaker centroids; `ScriptedLiveBackend` for tests |
| `diarize.py` | silero-VAD regions → ECAPA embeddings → agglomerative clustering, silhouette k selection |
| `summarize.py` | prompt builders (7 visible templates + 1 hidden legacy alias × 3 lengths × N output languages incl. zh-TW), chunk + context-overflow retry, thinking-suppression payloads |
| `translate.py` `translator.py` | resident streaming translation (sentence-buffered), llama-server launcher (`--ctx-size` 16 K, `-ngl 99`) |
| `llm_setup.py` | never-skip LLM slot: adopt a local OpenAI server, else install llama.cpp (GitHub release, sha256-verified) + tier GGUF and run a managed llama-server; downloads verify via the OS cert store (truststore; `SSL_CERT_FILE`/`REQUESTS_CA_BUNDLE` override) |
| `tts.py` `voices.py` | Kokoro int8 dubbing (sherpa-onnx) / enrolled voice profiles, consent, monotonic sids, path-traversal-guarded slugs |
| `tiers.py` | model bundles per hardware tier (auto/minimum/balanced/best), license registry → NOTICES.md |
| `scenarios.py` | room-scenario presets (meeting/service/class/interview + user `~/.config/seconded/scenarios/*.json`); knob bundles only, no pipeline branches |
| `report.py` | md/pdf/vtt renderers (CJK-safe) |
| `static/` | no-build vanilla JS UI; all strings in `i18n.js` (en, zh, zh-TW, es); views in `static/*.html` + `static/js/` |

## Key endpoints (all local; token via cookie/`?token=`/Bearer/header)

`POST /start` (accepts `{scenario}`) `POST /ingest` (raw s16le 16 kHz PCM;
dropped while paused) `POST /end` `POST /pause` `/resume` `GET /events`
(SSE; `?lang=en,ko` filters translation/utterance_translated/tts_ready/
translation_off) `POST /cancel /reset /regenerate /login /upload`
`GET /api/state /api/live /api/tiers /api/templates /api/history /api/tts
/api/translate /api/scenarios /api/share /api/qr?text= /api/voices[/<name>] (POST+DELETE)`
`POST /api/settings /api/translate (multi-target: enabled/target/replace/
remove_target/glossary/dub) /api/tts /api/voices /api/voices/harvest
/api/translate/text /api/session/name`
`GET /download/<kind> /history/<dir>/view /history/<dir>/download/<kind>`
`POST /history/<dir>/rename|regenerate|rediarize` `DELETE /history/<dir>`
`GET /rootca`

Views: `/` & `/session` console · `/welcome` scenario picker · `/captions`
projector screen (`?to=`/`?src=1`) · `/watch` phone join (`?to=`/`?dub=1`/
`?join=1`).

## Storage

- Meetings: `~/.local/share/seconded/meetings/<dir>/` →
  `audio.wav transcript.{txt,vtt} summary.md meta.json`
- Profiles: `~/.config/seconded/profiles/*.json` (0600; compile → flags only)
- Models: `~/.cache/huggingface/` + `~/.cache/seconded/models/` (auto-setup
  LLM: GGUF in `models/llm/`, llama.cpp runtime in `~/.cache/seconded/llama/`)
- Voice profiles: `~/.local/share/seconded/voices/` (env `SECONDED_VOICES_DIR`)

## Env / flags

`server.py --help` lists flags; each has an env alias
(`ASR_BACKEND, ASR_MODEL, ASR_ALIGNER, ASR_DEVICE, SUMMARY_API_URL,
SUMMARY_MODEL, SUMMARY_TIMEOUT, SUMMARY_LOAD_WAIT, SUMMARY_RETRIES,
SUMMARIZE_TIMEOUT, SUMMARIZE_MAX_CHARS, SUMMARIZE_MAX_TOKENS, SECONDED_TIER,
SECONDED_LIVE_BACKEND, LIVE_ASR_MODEL, LIVE_COMMIT_MODEL, LIVE_ASR_LANGUAGE,
SECONDED_TTS_BACKEND, SECONDED_TTS_URL, SECONDED_TTS_VOICE, SECONDED_LLM_URL,
SECONDED_LLM_INSTALL, SECONDED_LLM_CTX, SECONDED_TOKEN, SECONDED_CACHE_DIR,
TRANSLATE_TIMEOUT, TRANSLATE_MAX_TOKENS, TRANSLATE_MAX_CONCURRENCY,
DIAR_BACKEND, MEETINGS_OUTPUT_DIR, …`; legacy `LM_STUDIO_*` aliases still
read). Precedence: flag > env > default. Model downloads also honor upstream
`HF_ENDPOINT` (mirror) + `HTTPS_PROXY`, and default `HF_HUB_DISABLE_XET=1`
(Xet's extra CDN hosts hang firewalled downloads; set `0` to re-enable).
HTTPS verify uses the OS cert store (truststore) unless `SSL_CERT_FILE` /
`REQUESTS_CA_BUNDLE` is set.

## Test entry points

Each `tests/test_*.py` runs standalone (`python tests/test_x.py`) or under
pytest. `tests/test_smoke.py` targets a running server and self-skips.
CI: `.github/workflows/tests.yml` (3.10/3.12/3.13, minimal deps, pytest +
compileall + node --check).

## Known limits (also README “Notes / known limits”)

Session buffers grow with total transcribed audio (restart long-lived
servers); diarization under heavy overlap degrades; PDF export unsupported
on Windows; live lane degrades by availability — hybrid → whisper-live
(dedicated per-utterance whisper, no partials) → sherpa streaming → classic
~45 s block lane.
