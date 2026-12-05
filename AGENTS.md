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
| `server.py` | Flask routes, SSE (`/events`), session state machine (`idle→live→finalizing→done`), upload+ffmpeg, final pass orchestration, HTTPS boot (mkcert/openssl), auth token gate |
| `cli.py` | `seconded launch/stop/status/doctor`, profiles → server flags |
| `asr_engine.py` | offline ASR abstraction: `qwen` (Qwen3-ASR+ForcedAligner) / `faster-whisper`; long-audio chunking ≤45 s with timestamp merge |
| `live.py` | streaming lane: VAD micro-segments → hybrid two-speed ASR (sherpa zipformer partials + faster-whisper commit lane; falls back to whisper-live/sherpa), online speaker centroids; `ScriptedLiveBackend` for tests |
| `diarize.py` | silero-VAD regions → ECAPA embeddings → agglomerative clustering, silhouette k selection |
| `summarize.py` | prompt builders (8 templates × 3 lengths × N output languages incl. zh-TW), chunk + context-overflow retry, thinking-suppression payloads |
| `translate.py` `translator.py` | resident streaming translation (sentence-buffered), llama-server launcher (`--ctx-size` 16 K, `-ngl 99`) |
| `llm_setup.py` | never-skip LLM slot: adopt a local OpenAI server, else install llama.cpp (GitHub release, sha256-verified) + tier GGUF and run a managed llama-server |
| `tts.py` `voices.py` | Kokoro int8 dubbing (sherpa-onnx) / enrolled voice profiles, consent, monotonic sids, path-traversal-guarded slugs |
| `tiers.py` | model bundles per hardware tier (auto/minimum/balanced/best), license registry → NOTICES.md |
| `report.py` | md/pdf/vtt renderers (CJK-safe) |
| `static/` | no-build vanilla JS UI; all strings in `i18n.js` (en, zh, zh-TW, es) |

## Key endpoints (all local; token via cookie/`?token=`/Bearer)

`POST /start` `POST /audio` (webm stream) `POST /stop` `GET /events` (SSE)
`GET/POST /api/state /api/settings /api/translate /api/tts /api/live
/api/history /api/voices/* /api/templates /api/tiers` `POST /upload`
`GET /meeting/<id>/<file>` `GET /rootca`

## Storage

- Meetings: `~/.local/share/seconded/meetings/<dir>/` →
  `audio.wav transcript.{txt,vtt} summary.md meta.json`
- Profiles: `~/.config/seconded/profiles/*.json` (0600; compile → flags only)
- Models: `~/.cache/huggingface/` + `~/.cache/seconded/models/` (auto-setup
  LLM: GGUF in `models/llm/`, llama.cpp runtime in `~/.cache/seconded/llama/`)
- Voice profiles: `~/.local/share/seconded/voices/` (env `SECONDED_VOICES_DIR`)

## Env / flags

`server.py --help` lists flags; each has an env alias
(`ASR_BACKEND, ASR_MODEL, ASR_DEVICE, SUMMARY_API_URL, SUMMARY_MODEL,
SUMMARIZE_MAX_CHARS, SECONDED_TIER, SECONDED_LIVE_BACKEND, LIVE_ASR_MODEL,
LIVE_COMMIT_MODEL, LIVE_ASR_LANGUAGE, SECONDED_TTS_BACKEND, SECONDED_LLM_URL,
SECONDED_LLM_INSTALL, SECONDED_LLM_CTX, SECONDED_TOKEN, DIAR_BACKEND,
MEETINGS_OUTPUT_DIR, …`). Precedence: flag > env > default.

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
