# Seconded — local meeting transcription & summarization
# Copyright (C) 2026 Seconded contributors
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.

"""Seconded server.

Modes:
  python server.py                 # wait for a client to stream audio in
  python server.py --file X.wav    # run the full pipeline on a local file (test)
  python server.py --no-live       # skip live subtitles; only final pass at end

Flow (stream mode):
  POST /start            -> new session, load ASR model if needed
  POST /ingest           # raw s16le mono 16kHz PCM chunks (any size)
  GET  /events           # SSE: live subtitle lines + status updates
  POST /end              # stop ingest; final pass: ASR (+timestamps), diarize,
                         # summarize via local OpenAI-compatible backend;
                         # artifacts -> outputs dir
  POST /cancel           # force-stop the current run at its next checkpoint

Upload mode (web UI "Upload file"):
  POST /upload           # multipart field 'file' — any audio or video container;
                         # ffmpeg extracts the audio track, then same pipeline as above.

Web UI at http://<host>:8765/ shows live subtitles with speaker colors.
Downloads: /download/transcript.md, /download/summary.md, /download/vtt, /download/pdf
"""
import argparse
import faulthandler
import hmac
import itertools
import json
import logging
import os
import queue
import re
import signal
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

# Hugging Face's default high-throughput Xet backend (hf_xet) streams from
# extra hosts that firewalled / proxy / certain-region networks often
# black-hole — the download then silently retries forever, which users see as
# "stuck downloading the model". The classic CDN path is proxy-friendly and
# single-host, so use it by default. Export HF_HUB_DISABLE_XET=0 to re-enable
# Xet. Must be set before huggingface_hub is imported (llm_setup does this too
# for standalone runs).
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

# SIGUSR1 → full thread dump to stderr (non-fatal), for hang debugging.
# POSIX-only signal: Windows has no SIGUSR1 (import would crash the server).
if hasattr(signal, "SIGUSR1"):
    faulthandler.register(signal.SIGUSR1, all_threads=True)
from collections import deque
from datetime import datetime

import numpy as np
import soundfile as sf
from flask import Flask, Response, jsonify, request, send_file

from asr_engine import ASREngine, BACKENDS, join_text
from diarize import SpeakerSegment, assign_speakers, diarize, load_embedder
import live as livemod
import llm_setup
import summarize as _summarize_mod
from summarize import summarize
import report
import scenarios as _scenarios
import tiers
import translate as _translate_mod
import translator as _translator_mod
import tts as _tts_mod
import voices as _voices

SR = 16000
LIVE_WINDOW_S = 12      # rolling window for live subtitles (demo mode)
OUTPUT_ROOT = os.path.expanduser(
    os.environ.get("MEETINGS_OUTPUT_DIR", "~/.local/share/seconded/meetings"))

# Live-subtitle mode: "final" (default — the configured ASR model does live +
# final) or None (--no-live).
LIVE_MODE = "final"
# Pre-transcribe the meeting in blocks while it runs (subtitles come from the
# same pass; the post-meeting wait shrinks to tail + diarization + summary).
INCREMENTAL = True
DIAR_BACKEND = os.environ.get("DIAR_BACKEND", "ecapa")  # ecapa | resemblyzer
# Streaming live pipeline (issue #2): auto (default) | off | hybrid | sherpa |
# whisper-live | fake | qwen | faster-whisper. "auto" picks the best lane this
# machine can run (live.auto_kind): hybrid — streaming partials + committed
# text from the live commit model — when both packages are installed, else a
# dedicated whisper batch lane, else sherpa streaming, else the classic
# block-based lane. Overridable with --live-backend / env
# SECONDED_LIVE_BACKEND + LIVE_ASR_MODEL + LIVE_COMMIT_MODEL.
LIVE_BACKEND = (os.environ.get("SECONDED_LIVE_BACKEND") or "auto").lower()
LIVE_ASR_MODEL = os.environ.get("LIVE_ASR_MODEL") or None
LIVE_COMMIT_MODEL = (os.environ.get("LIVE_COMMIT_MODEL")
                     or livemod.DEFAULT_COMMIT_MODEL)
# LLM slot auto-setup (never skip the summarizer/translator): auto (default)
# | off. "auto" = when no endpoint is configured AND none is discovered on
# the local ports, install the llama.cpp runtime + the tier's GGUF in the
# background and run a resident llama-server (llm_setup.py).
# Env: SECONDED_LLM_INSTALL; overridden by --llm-install.
LLM_INSTALL = (os.environ.get("SECONDED_LLM_INSTALL") or "auto").lower()
# Server-side TTS for translated speech (issue #3): auto (default) | off |
# sherpa | http | fake. "auto" = sherpa-onnx with the zh+en Kokoro int8 model
# (one-time download on first use); audio is still only produced while a
# client has opted into dubbed voice.
TTS_BACKEND = (os.environ.get("SECONDED_TTS_BACKEND") or "auto").lower()
TTS_MODEL = os.environ.get("SECONDED_TTS_MODEL") or None
TTS_URL = os.environ.get("SECONDED_TTS_URL") or None
# model bundle tier in use ("off" = today's per-flag defaults; see tiers.py
# and issue #1). Set from --tier / SECONDED_TIER in the main block.
ACTIVE_TIER = "off"
# summary-language picker (UI "Summary settings"); "auto" detects per meeting.
# Codes must exist in summarize.LANG_NAMES ("auto" handled separately).
SUMMARY_LANGS = ["en", "zh", "zh-TW", "es", "fr", "de", "pt", "ja", "ko"]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger("server")

app = Flask(__name__)
# uploads: allow up to 2 GB (long meeting recordings)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 ** 3
engine = ASREngine()

# ---------------------------------------------------------------- auth (opt-in)
# Off by default: local/LAN users need no credentials. Enable with
# --auth-token / SECONDED_TOKEN when the server might be reachable by others.
AUTH_TOKEN = None
AUTH_COOKIE = "seconded_token"
# paths reachable without a token: login itself + the CA download (needed to
# trust the HTTPS cert before the browser will talk to the app at all)
AUTH_EXEMPT = {"/login", "/rootca", "/favicon.ico"}

LOGIN_HTML = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Seconded — sign in</title><style>
body{font:15px/1.6 -apple-system,"Segoe UI",Roboto,sans-serif;background:#0b0e14;
color:#e7ecf5;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
.card{background:#131826;border:1px solid #252d42;border-radius:14px;padding:32px;
width:min(360px,90vw)}
h1{font-size:20px;margin:0 0 4px}.sub{color:#8b96ad;font-size:13px;margin-bottom:20px}
input{width:100%;box-sizing:border-box;padding:10px 12px;border-radius:8px;
border:1px solid #252d42;background:#0b0e14;color:#e7ecf5;font-size:15px}
button{margin-top:14px;width:100%;padding:10px;border:0;border-radius:8px;
background:#5b8cff;color:#fff;font-size:15px;cursor:pointer}
.err{color:#ff5d5d;font-size:13px;margin-top:10px;display:none}
</style></head><body><form class="card" method="POST" action="/login">
<h1>🎙 Seconded</h1><div class="sub">This server is protected. Enter its access token.</div>
<input type="password" name="token" placeholder="Access token" autofocus required>
<button type="submit">Sign in</button>
<div class="err" __ERR__>Wrong token — try again.</div>
</form></body></html>"""


def _token_ok(candidate):
    if not candidate or AUTH_TOKEN is None:
        return False
    # encode to bytes: compare_digest rejects non-ASCII str (a hostile client
    # sending unicode tokens must get 401, not a 500)
    return hmac.compare_digest(str(candidate).encode("utf-8"),
                               str(AUTH_TOKEN).encode("utf-8"))


def _wants_html():
    """True for browser navigations/form posts (prefer text/html over JSON)."""
    accept = request.accept_mimetypes
    return accept["text/html"] > 0 and accept["text/html"] >= accept["application/json"]


@app.before_request
def require_token():
    if not AUTH_TOKEN or request.path in AUTH_EXEMPT:
        return None
    if _token_ok(request.cookies.get(AUTH_COOKIE)) or \
       _token_ok(request.headers.get("X-Seconded-Token")) or \
       _token_ok(request.headers.get("Authorization", "").removeprefix("Bearer ").strip()) or \
       _token_ok(request.args.get("token")):   # SSE/EventSource can't set headers
        return None
    if request.path == "/" and request.method == "GET":
        return LOGIN_HTML.replace("__ERR__", 'style="display:block"' if request.args.get("bad") else "")
    if _wants_html() and request.method == "GET":
        return LOGIN_HTML.replace("__ERR__", "")
    return jsonify(error="unauthorized", hint="pass the access token via login cookie, "
                   "X-Seconded-Token header, or ?token="), 401


@app.route("/login", methods=["POST"])
def login():
    token = (request.form.get("token") or request.headers.get("X-Seconded-Token")
             or (request.get_json(silent=True) or {}).get("token", ""))
    if not _token_ok(token):
        if _wants_html():
            return LOGIN_HTML.replace("__ERR__", 'style="display:block"')
        return jsonify(error="bad token"), 401
    if _wants_html():
        resp = app.make_response("")
        resp.status_code = 302
        resp.headers["Location"] = "/"
    else:
        resp = jsonify(ok=True, redirect="/")
    resp.set_cookie(AUTH_COOKIE, token, httponly=True, samesite="Lax", max_age=86400 * 30)
    return resp


_SESSION_GEN = itertools.count(1)


class Session:
    def __init__(self):
        # generation id: background workers from a previous session must never
        # touch the state of the one that replaced it (see _worker_body)
        self.gen = next(_SESSION_GEN)
        self.buffer = deque()          # float32 samples
        self.total_samples = 0
        self.last_live_at = -1e9       # sample index last live-transcribed up to
        self.live_line = None          # (text, window_start) currently on screen
        self.committed = []            # list of dicts: start,end,text,speaker
        self.speakers = {}             # speaker_id -> color
        self.events = []               # SSE log for late joiners
        self.status = "idle"
        self.error = None
        self.meeting_dir = None      # set when final pass writes artifacts
        self.final_segments = []     # SpeakerSegment list from last final pass
        self.meta = {}               # language/duration/speakers for reports
        self.name = None             # user-chosen session name (UI)
        self.summary_template = "action"    # summary template id (see summarize.TEMPLATES)
        self.summary_length = "medium"      # summary length id (see summarize.LENGTHS)
        self.summary_lang = "auto"          # "auto" = detect from transcript
        self.created_at = datetime.now().isoformat(timespec="seconds")
        # lock + lifecycle events survive re-initialization: _reuse_session()
        # re-inits this object in place while background threads may still
        # hold references, so the same objects are reused (cleared), never
        # swapped underneath them
        self.lock = getattr(self, "lock", None) or threading.Lock()
        self.ingest_bytes = 0        # bytes received via /ingest (diagnostics)
        self.last_ingest_at = None   # monotonic time of last ingest chunk
        self.abort_event = getattr(self, "abort_event", None) or threading.Event()
        self.abort_event.clear()     # set by POST /cancel → stop processing
        # incremental transcription: blocks finished while the meeting runs,
        # so the post-meeting wait is only the tail + diarization + summary
        self.transcript_blocks = []  # [{start, lang, text, items}]
        self.blocks_done = 0         # samples fully transcribed
        self.worker_done = getattr(self, "worker_done", None) or threading.Event()
        self.worker_done.set()       # set = no worker pending; cleared on start
        # live translation (per-session; enabled via /api/translate) —
        # one lane per ACTIVE TARGET language so a room can serve English
        # and Korean captions from the same speech at the same time
        self.trans_targets = {}      # target code -> {"source", "target"}
        self.trans_done = {}         # target -> samples whose blocks were translated
        self.trans_fail = {}         # target -> consecutive translation failures
        self.trans_thread = None     # block-lane daemon (live mode only)  # type: ignore[var-annotated]
        # scenario preset applied at /start (meeting|service|class|…|custom id)
        self.scenario = None
        self.trans_suggested = []    # scenario-suggested pairs (never auto-enabled)
        # terminology hints appended to the translator + summary prompts
        self.glossary = ""
        # pause: /ingest keeps answering but audio is dropped (worship songs,
        # prayer, breaks) — the record simply skips those spans
        self.paused = False
        # streaming live pipeline (issue #2, live.LivePipeline) while status
        # is live; stopped + readied on end/cancel/reset (see _reuse_session)
        self.live = None
        # streaming translators (issue #3) consuming live utterances, one per
        # active target; tts_targets gates server-side dubbing per language
        self.translators = {}        # target -> StreamingTranslator
        # groups the pipeline's micro-utterances into sentence units before
        # the translator (live-quality review); one per target, stopped with
        # the translators
        self.utt_groups = {}         # target -> UtteranceGrouper
        self.tts_targets = set()     # active dubbing languages
        self.tts_enabled = False     # = bool(tts_targets), kept in sync
        # session speaker id -> enrolled voice profile sid (issue #4)
        self.speaker_voices = {}

    def push(self, pcm_bytes: bytes):
        self.push_arr(np.frombuffer(pcm_bytes, dtype=np.int16)
                      .astype(np.float32) / 32768.0)

    def push_arr(self, arr: np.ndarray):
        with self.lock:
            self.buffer.extend(arr.tolist())
            self.total_samples += len(arr)
            self.ingest_bytes += len(arr) * 2
            self.last_ingest_at = time.monotonic()

    def load_audio(self, arr: "np.ndarray"):
        """Load a full float32 mono array at once (file mode)."""
        with self.lock:
            self.buffer = deque(arr.tolist())
            self.total_samples = len(arr)

    def audio(self) -> np.ndarray:
        with self.lock:
            return np.array(self.buffer, dtype=np.float32) if self.buffer else np.zeros(0, np.float32)


session = Session()
sse_clients = []  # list of queues
sse_lock = threading.Lock()
# serializes session lifecycle transitions (/start /end /reset /cancel):
# concurrent requests used to race the check-then-set of session.status —
# e.g. /end + /cancel both reading "live" ran the final pass on a session
# /cancel had already reset. session.lock cannot guard this: background
# threads hold it while streaming audio, and it belongs to the old session
# across a reuse.
_xfer = threading.Lock()


def _reuse_session():
    """Re-initialize the global session for a new run, keeping the user's
    summary settings — /api/settings says they apply to the next run, and the
    UI only re-pushes them on change, so a reset must not discard them."""
    tpl, ln, sl = session.summary_template, session.summary_length, session.summary_lang
    if session.live is not None:
        # never leak a live pipeline into the next session
        try:
            session.live.stop(flush=False)
        except Exception:
            log.debug("live pipeline stop failed", exc_info=True)
    _stop_translation_lane(timeout=10)
    for _p in _TTS_FILES.values():        # unlink the dub clips, not just the index
        try:
            os.remove(_p)
        except OSError:
            pass
    _TTS_FILES.clear()
    session.__init__()
    session.summary_template, session.summary_length = tpl, ln
    session.summary_lang = sl


def sse_broadcast(event: str, data: dict):
    payload = {"event": event, "data": data}
    with sse_lock:
        session.events.append(payload)
        if len(session.events) > 300:      # cap replay buffer (long-lived service)
            del session.events[:-300]
        for q in sse_clients:
            try:
                q.put_nowait(payload)
            except Exception:
                pass


# events a per-language client must not see (they belong to other targets)
_TARGET_EVENTS = ("translation", "utterance_translated", "tts_ready",
                  "translation_off")


def _event_for_langs(payload: dict, langs) -> bool:
    """/events?lang=en,ko filter: pass everything untargeted (status, live,
    utterance, final, paused…) and only the client's own languages."""
    if not langs:
        return True
    ev = payload["event"]
    if ev in _TARGET_EVENTS:
        target = payload["data"].get("target")
        if target is None and ev == "translation_off":
            return True            # "all translation stopped" reaches everyone
        return target in langs
    return True


def fmt_ts(sec: float) -> str:
    h = int(sec // 3600); m = int((sec % 3600) // 60); s = sec % 60
    return f"{h:02d}:{m:02d}:{s:05.2f}"


def _write_json(path: str, obj):
    """Atomic JSON write (unique temp file + rename). A crash mid-write used
    to truncate meta.json — and _list_history() silently hides sessions it
    can't parse, so the whole meeting disappeared from the sidebar. The temp
    name is unique: with a fixed ".tmp" path, two concurrent writers of the
    same file (final pass + rename/auto-naming) corrupted each other."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".",
                               prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- live loop

def _transcribe_block(chunk: np.ndarray, sr: int):
    """Transcribe one <=45 s block with timestamps via the engine facade.
    Returns (lang, text, items)."""
    lang, text, items = engine.transcribe_with_timestamps(chunk, sr)
    return lang or "", text or "", list(items or [])


def _sync_tts_enabled():
    """session.tts_enabled mirrors "any dubbing language active" (single
    switch for old clients; per-language state lives in tts_targets)."""
    session.tts_enabled = bool(session.tts_targets)


def _disable_translation_target(target: str, reason: str = "errors",
                                timeout: float = 5.0):
    """Drop one active translation language: stop its streaming lane, its
    dubbing, and tell every client (`translation_off` carries the target).
    Safe to call from the translator's own worker thread (join-self is
    caught); the block lane notices the shrunken dict on its next pass."""
    with session.lock:
        existed = session.trans_targets.pop(target, None) is not None
        session.trans_done.pop(target, None)
        session.trans_fail.pop(target, None)
        session.tts_targets.discard(target)
        grp = session.utt_groups.pop(target, None)
        tr = session.translators.pop(target, None)
    _sync_tts_enabled()
    if grp is not None:
        try:
            grp.stop()
        except Exception:
            log.debug("utterance grouper stop failed", exc_info=True)
    if tr is not None:
        try:
            tr.stop(timeout=timeout)
        except Exception:
            log.debug("translator stop failed (own thread?)", exc_info=True)
    if existed:
        sse_broadcast("translation_off", {"reason": reason, "target": target})


def translation_loop():
    """Translate transcript blocks as they finish — one text request per
    ~45 s block per ACTIVE TARGET on the local summary backend. Stops when
    the session stops being live or the last target is turned off; a target
    whose backend keeps failing is dropped on its own (translation_off)."""
    last_err = 0.0
    while session.status == "live" and session.trans_targets:
        progressed = False
        for cfg in list(session.trans_targets.values()):
            tgt = cfg["target"]
            done = session.trans_done.get(tgt, 0)
            if done >= session.blocks_done:
                continue
            # oldest not-yet-translated block (trans_done = sample boundary)
            idx = next((i for i, b in enumerate(session.transcript_blocks)
                        if (b["start"] + 45.0) * SR > done), None)
            if idx is None:
                continue
            blk = session.transcript_blocks[idx]
            nxt = session.transcript_blocks[idx + 1] if idx + 1 < len(session.transcript_blocks) else None
            session.trans_done[tgt] = int((nxt["start"] if nxt else blk["start"] + 45.0) * SR)
            progressed = True
            text = (blk.get("text") or "").strip()
            if not text:
                continue
            try:
                out = _translate_mod.translate(text, source=cfg.get("source", "auto"),
                                               target=tgt,
                                               glossary=session.glossary or None)
                if out is None:    # backend busy — retry this block a little later
                    session.trans_done[tgt] = int(blk["start"] * SR)
                    time.sleep(4)
                    continue
                session.trans_fail[tgt] = 0
                if out:
                    sse_broadcast("translation",
                                  {"text": out, "source_text": text,
                                   "t": round(blk["start"], 1),
                                   "target": tgt, "lang": blk.get("lang") or ""})
            except Exception as e:
                fails = session.trans_fail[tgt] = session.trans_fail.get(tgt, 0) + 1
                # retry the same block once the backend recovers
                session.trans_done[tgt] = int(blk["start"] * SR)
                # rate-limit failure chatter; auto-disable after a string of failures
                if time.time() - last_err > 30:
                    last_err = time.time()
                    sse_broadcast("status", {"msg": f"translation error: {e} — "
                                        "check your LLM backend (`seconded doctor`)"})
                if fails >= 5:
                    _disable_translation_target(tgt, reason="errors")
                    time.sleep(5)
        if not progressed:
            time.sleep(1.0)


def _restart_translation():
    """(Re)start the translation daemon after the ASR worker (re)starts; the
    worker exits with the session, and so must its translator. Sessions with
    the streaming pipeline translate per utterance instead (issue #3)."""
    if not (session.trans_targets and session.status == "live"):
        return
    if session.live is not None:
        return
    if session.trans_thread and session.trans_thread.is_alive():
        return
    session.trans_thread = threading.Thread(target=translation_loop, daemon=True)
    session.trans_thread.start()


# ------------------------------------------------------------ live pipeline


def _live_kind() -> str:
    """Resolve the live ASR backend flag: off | auto→best lane available
    (hybrid > whisper-live > sherpa) | explicit name. See live.create_backend
    for the registry."""
    kind = LIVE_BACKEND
    if kind in ("", "off", "none"):
        return "off"
    if kind == "auto":
        return livemod.auto_kind()
    return kind


def _on_live_utterance(utt: dict):
    with session.lock:
        session.committed.append(dict(utt))
    sse_broadcast("utterance", utt)
    if session.tts_enabled:
        pl = session.live
        if pl is not None and pl.tracker is not None:
            # runs on the pipeline thread, right after this utterance's
            # embedding was computed -> safe to grab it here
            _match_speaker_voice(utt.get("speaker"), pl.tracker.last_embedding)
    grp_list = list(session.utt_groups.values())
    for grp in grp_list:
        grp.feed(utt)        # sentence-shaped units -> streaming translation


def _start_live_pipeline():
    """Build + load the streaming live pipeline (issue #2), or None when
    disabled. Raises when the backend exists but fails to load — the caller
    turns that into a status event; the meeting continues without it."""
    kind = _live_kind()
    if kind == "off":
        return None
    batch = kind in ("qwen", "faster-whisper", "faster_whisper", "whisper")
    backend = livemod.create_backend(
        kind, model=LIVE_ASR_MODEL, engine=engine if batch else None,
        commit_model=LIVE_COMMIT_MODEL)
    backend.load()
    tracker = None
    try:
        tracker = livemod.OnlineSpeakerTracker(load_embedder(DIAR_BACKEND))
    except Exception as e:
        log.warning("online speaker labels disabled: %s", e)
        sse_broadcast("status", {"msg": f"live speaker labels disabled: {e}"})
    pl = livemod.LivePipeline(
        backend, tracker=tracker,
        on_partial=lambda t: sse_broadcast("live", {
            "text": t, "partial": True,
            "t": round(session.total_samples / SR, 1)}),
        on_utterance=_on_live_utterance,
        on_status=lambda m: sse_broadcast("status", {"msg": m}))
    log.info("live pipeline on: %s (speakers: %s)", backend.description,
             "online" if tracker else "off")
    sse_broadcast("status", {"msg": f"live ASR: {backend.description}"})
    return pl


# ------------------------------------------- live translation + dubbing lane

_TTS = None                                  # resident _tts_mod backend
_TTS_FAILED = False                          # one load attempt per config;
                                             # POST /api/tts retries forcibly
_TTS_LOCK = threading.Lock()
_translator_lock = threading.Lock()          # streaming translator creation
_TTS_FILES: dict = {}                        # served name -> wav path (live session)
_TTS_SEQ = itertools.count(1)
_tts_q: "queue.Queue" = queue.Queue(maxsize=64)
_tts_thread = None


def _ensure_tts(force: bool = False):
    """Load the configured server TTS backend once (issue #3). Returns None
    when it is off or broken; a broken backend never sinks a meeting and is
    not retried per sentence — POST /api/tts {"enabled":true} forces a retry
    (e.g. after fixing --tts-model or coming back online)."""
    global _TTS, _TTS_FAILED
    with _TTS_LOCK:
        if _TTS is None and not (_TTS_FAILED and not force):
            _TTS_FAILED = False
            if TTS_BACKEND not in ("", "off", "none"):
                try:
                    b = _tts_mod.create_backend(TTS_BACKEND, model=TTS_MODEL,
                                                url=TTS_URL)
                    b.load()
                    _TTS = b
                    log.info("server TTS on: %s", b.description)
                except Exception as e:
                    _TTS_FAILED = True
                    if TTS_BACKEND == "auto":
                        # optional fast-path not installed — the classic
                        # lane + browser voices are the designed fallback,
                        # not something to alarm the user about
                        log.info("server dubbing voice off (sherpa-onnx not "
                                 "installed, or --tts-model missing): %s", e)
                    else:
                        log.warning("server TTS unavailable: %s", e)
                        sse_broadcast("status", {"msg": f"server TTS unavailable: {e}"})
        return _TTS


def _voice_for(speaker: int):
    """Voice a dubbed sentence is spoken with (issue #4): the enrolled voice
    profile matched to this session speaker, else None (stock voice). Only
    pre-enrolled, consented profiles ever appear in this map."""
    return session.speaker_voices.get(speaker)


def _match_speaker_voice(speaker, embedding):
    """Try to bind a session speaker to an enrolled profile from one
    utterance embedding. First match sticks; an unenrolled speaker never
    matches anything (consent invariant, issue #4)."""
    if speaker is None or speaker < 0 or embedding is None:
        return
    if speaker in session.speaker_voices:
        return
    try:
        sid, name = _voices.voice_for_embedding(embedding)
    except Exception:
        log.debug("voice profile match failed", exc_info=True)
        return
    if sid:
        session.speaker_voices[speaker] = sid
        log.info("speaker %d matched enrolled voice %r", speaker, name)
        sse_broadcast("status", {"msg": f"speaker {speaker + 1} will be dubbed "
                                        f"in enrolled voice “{name}”"})


def _tts_pump():
    """Serialized TTS worker: translate-sentence -> wav -> clients. Lives
    while the session is live; exits quietly afterwards."""
    fails = 0
    while True:
        try:
            sentence, t0, spk, target = _tts_q.get(timeout=0.5)
        except queue.Empty:
            if session.status != "live":
                return
            continue
        if target not in session.tts_targets:
            continue         # dubbing switched off for this language while queued
        if _TTS is None:
            _ensure_tts()      # lazy/auto: may still be warming up
        if _TTS is None:
            # sentences that arrive before an auto TTS finished loading are
            # skipped; dubbing continues with the next ones
            continue
        try:
            wav = _TTS.synth(sentence, voice=_voice_for(spk))
            fails = 0
        except Exception as e:
            fails += 1
            log.warning("TTS synth failed: %s", e)
            if fails >= 3:
                session.tts_targets.clear()
                _sync_tts_enabled()
                sse_broadcast("status", {"msg": f"server TTS disabled: {e}"})
                return
            continue
        name = f"utt{next(_TTS_SEQ)}.wav"
        d = os.path.join(tempfile.gettempdir(), "seconded-tts")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, name)
        with open(path, "wb") as f:
            f.write(wav)
        _TTS_FILES[name] = path
        # bounded clip cache: unlink oldest beyond the retention cap, or a
        # long-lived service quietly fills /tmp one sentence at a time
        while len(_TTS_FILES) > 240:
            oldk, oldp = next(iter(_TTS_FILES.items()))
            del _TTS_FILES[oldk]
            try:
                os.remove(oldp)
            except OSError:
                pass
        sse_broadcast("tts_ready", {"url": f"/api/tts/{name}", "t": t0,
                                    "speaker": spk, "text": sentence,
                                    "target": target})


def _tts_chunks(sentence: str, max_chars: int = 48) -> list:
    """Split a long dubbing sentence at clause boundaries. The dub lane is
    serialized (one TTS at a time), so a single 120-char sentence would hold
    the first audio hostage behind its whole synthesis time; small chunks
    synthesize first-packet-fast and play back to back with natural pauses."""
    if len(sentence) <= max_chars:
        return [sentence]
    out, rest = [], sentence
    while len(rest) > max_chars:
        window = rest[:max_chars]
        cut = max(window.rfind(p) for p in ",、，；;：:！!？?。. ") + 1
        if cut <= 3:                       # no usable boundary in view
            cut = window.rfind(" ") + 1 or max_chars
        piece, rest = rest[:cut].strip(), rest[cut:].strip()
        if piece:
            out.append(piece)
    if rest:
        out.append(rest)
    return out or [sentence]


def _on_live_sentence(sentence: str, utt: dict, target: str):
    """Sentence lane: as the translator streams sentences, dub them (TTS off
    unless the session enabled dubbing for this target language and a server
    backend is configured)."""
    global _tts_thread
    if target not in session.tts_targets or _ensure_tts() is None:
        return
    chunks = _tts_chunks(sentence)
    free = _tts_q.maxsize - _tts_q.qsize()
    if free < len(chunks):
        # queue full: drop the whole sentence rather than dub half of it
        return
    for chunk in chunks:
        try:
            _tts_q.put_nowait((chunk, utt.get("start"), utt.get("speaker", -1),
                               target))
        except queue.Full:
            return
    if _tts_thread is None or not _tts_thread.is_alive():
        _tts_thread = threading.Thread(target=_tts_pump, daemon=True,
                                       name="tts-out")
        _tts_thread.start()


def _on_live_translation(utt: dict, text: str, sentences: list, target: str):
    sse_broadcast("utterance_translated", {
        "t": utt.get("start"), "text": text, "source_text": utt.get("text"),
        "speaker": utt.get("speaker", -1), "target": target})


def _stop_translation_lane(timeout: float = 10.0):
    """Release every pending utterance group and stop the streaming
    translators (session teardown, translation off). Order matters: each
    grouper releases its last sentence INTO its translator before it stops."""
    with session.lock:
        grps = list(session.utt_groups.values())
        trs = list(session.translators.values())
        session.utt_groups.clear()
        session.translators.clear()
    for grp in grps:
        try:
            grp.stop()
        except Exception:
            log.debug("utterance grouper stop failed", exc_info=True)
    for tr in trs:
        try:
            tr.stop(timeout=timeout)
        except Exception:
            log.debug("translator stop failed", exc_info=True)


def _on_translator_status(msg: str, target: str):
    if msg == "errors":
        _disable_translation_target(target, reason="errors")
        sse_broadcast("status", {"msg": "live translation stopped: the LLM "
                                        "backend kept failing. Start it (LM Studio / "
                                        "llama-server / Ollama), then switch "
                                        "translation back on."})
    else:
        sse_broadcast("status", {"msg": msg})


def _ensure_live_translator():
    """Make sure every active target has a streaming translator when live
    translation is on AND the session runs the streaming pipeline; the
    block-based translation_loop keeps serving sessions without the pipeline."""
    if not (session.trans_targets and session.status == "live"
            and session.live is not None):
        return
    for cfg in list(session.trans_targets.values()):
        _ensure_target_translator(cfg)


def _ensure_target_translator(cfg: dict):
    """Bring up the streaming lane (grouper + translator) for ONE target."""
    target = cfg["target"]
    with _translator_lock:
        if session.translators.get(target) is not None:   # raced; keep the first
            return
        try:
            tr = _translator_mod.StreamingTranslator(
                source=cfg.get("source", "auto"), target=target,
                glossary=session.glossary or None,
                on_result=lambda utt, text, sents, t=target:
                    _on_live_translation(utt, text, sents, t),
                on_sentence=lambda s, utt, t=target: _on_live_sentence(s, utt, t),
                on_status=lambda m, t=target: _on_translator_status(m, t))
        except ValueError as e:
            sse_broadcast("status", {"msg": f"live translation unavailable: {e}"})
            return
        # micro-utterances -> sentence units -> translator (translation and
        # dubbing never see dangling fragments any more)
        session.translators[target] = tr
        session.utt_groups[target] = _translator_mod.UtteranceGrouper(sink=tr.feed)
        log.info("streaming translator on: %s -> %s", cfg.get("source", "auto"),
                 target)
    sse_broadcast("status", {"msg": f"live translation: streaming per utterance "
                                    f"({cfg.get('source', 'auto')} → {target})"})


def worker_loop():
    """Incremental transcription: transcribe the audio in ~45 s blocks as it
    arrives, so the post-meeting wait is only the unprocessed tail. Each
    finished block doubles as the live subtitle (one ASR pass does both).
    With the streaming live pipeline on, the pipeline owns the rolling
    subtitle lane and this worker only pre-transcribes for the final pass."""
    BLOCK_S = 45.0
    gen = session.gen
    try:
        _worker_body(BLOCK_S, gen)
    finally:
        # only the current session's worker may retire it; a leftover worker
        # from a replaced session must not clear the new session's event
        if gen == session.gen:
            session.worker_done.set()


def _worker_body(BLOCK_S: float, gen: int):
    fails = 0
    last_progress = 0.0
    while True:
        if session.abort_event.is_set() or session.gen != gen:
            break
        live = session.status == "live"
        total = session.total_samples
        done = session.blocks_done
        if total - done < int(3 * SR) and not live:
            break
        if total - done < int(BLOCK_S * SR) and live:
            time.sleep(1)
            continue
        if engine.model is None:
            if not live:
                break
            time.sleep(2)
            continue
        with session.lock:
            buf = np.array(session.buffer, dtype=np.float32)[done:]
        take = min(len(buf), int(BLOCK_S * SR))
        chunk = buf[:take]
        try:
            lang, text, items = _transcribe_block(chunk, SR)
            if session.gen != gen:
                break   # session replaced mid-transcribe: drop this block
            base = done / SR
            for it in items:
                it.start_time = round(it.start_time + base, 2)
                it.end_time = round(it.end_time + base, 2)
            session.transcript_blocks.append(
                {"start": base, "lang": lang, "text": text, "items": items})
            session.blocks_done = done + take
            fails = 0
            if text and LIVE_MODE is not None and session.live is None:
                sse_broadcast("live", {"text": " ".join(text.split()),
                                       "t": round((done + take) / SR, 1)})
        except Exception as e:
            fails += 1
            log.exception("incremental transcribe failed")
            sse_broadcast("status", {"msg": f"live ASR error: {e}"})
            if fails >= 5:
                # a persistently broken backend would retry forever; stop the
                # worker — the final pass transcribes everything not yet done
                sse_broadcast("status", {"msg": "live ASR keeps failing — "
                                                "incremental transcription stopped"})
                break
            time.sleep(5)
            continue
        now = time.time()
        if now - last_progress >= 30:
            last_progress = now
            sse_broadcast("status", {
                "msg": f"transcribed {session.blocks_done / SR / 60:.0f} of "
                       f"{session.total_samples / SR / 60:.0f} min"})


# ---------------------------------------------------------------- final pass

def write_outputs(meeting_dir: str, lang: str, text: str, timestamps, segments):
    os.makedirs(meeting_dir, exist_ok=True)
    # transcript.txt with speaker labels
    lines = []
    for seg in segments:
        spk = f"Speaker {seg.speaker + 1}" if seg.speaker >= 0 else "Speaker ?"
        lines.append(f"[{fmt_ts(seg.start)}] {spk}: {seg.text}")
    with open(os.path.join(meeting_dir, "transcript.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")

    # transcript.vtt (speaker in cue header)
    vtt = ["WEBVTT", ""]
    for i, seg in enumerate(segments):
        spk = f"Speaker {seg.speaker + 1}" if seg.speaker >= 0 else "Speaker ?"
        vtt += [str(i + 1), f"{fmt_ts(seg.start)} --> {fmt_ts(seg.end)}",
                f"<b>{spk}</b> {seg.text}", ""]
    with open(os.path.join(meeting_dir, "transcript.vtt"), "w") as f:
        f.write("\n".join(vtt))

    # summary.md (written by the summarizer thread)
    return os.path.join(meeting_dir, "summary.md")


def _finish_cancelled():
    """Worker reached an abort checkpoint: discard everything, go idle."""
    session.status = "idle"
    sse_broadcast("status", {"msg": "cancelled — nothing was saved"})


def final_pass():
    """Thread entry: no exception may leave the session stuck in
    'finalizing' — that state refuses /reset and /start alike."""
    try:
        _final_pass_body()
    except Exception as e:
        log.exception("final pass failed")
        session.status = "error"
        sse_broadcast("status", {"msg": f"processing failed: {e} "
                                        "(try /reset, then start over)"})


def _final_pass_body():
    t0 = time.time()
    timings = {}   # stage -> seconds, recorded into meta.json for the reports
    if session.abort_event.is_set():
        _finish_cancelled()
        return
    # live pipeline first: commit the speech still in flight so its utterances
    # belong to this meeting (and its worker thread stops touching state)
    live_utts = session.live.stop(flush=True) if session.live else []
    if engine.model is None:
        sse_broadcast("status", {"msg": f"loading ASR ({engine.description})…"})
        try:
            engine.load_final()
        except Exception as e:
            log.exception("final model load failed")
            session.status = "error"
            sse_broadcast("status", {"msg": f"failed to load final ASR: {e}"})
            return
    if session.abort_event.is_set():
        _finish_cancelled()
        return
    audio = session.audio()
    if len(audio) < SR:
        session.status = "error"
        if session.ingest_bytes == 0:
            msg = ("no audio received — the browser never sent any mic data. "
                   "Check that you allowed microphone access, and use https:// (or localhost).")
        elif time.monotonic() - (session.last_ingest_at or 0) > 5:
            msg = f"only {len(audio)/SR:.1f}s of audio received — stream stopped early?"
        else:
            msg = f"too little audio ({len(audio)/SR:.1f}s) to transcribe"
        sse_broadcast("status", {"msg": msg})
        return

    # incremental worker: wait for it to drain, then transcribe the tail.
    # (With --no-live/--no-incremental there are no blocks; the tail is all of it.)
    sse_broadcast("status", {"msg": "finishing transcription…"})
    session.worker_done.wait(timeout=6 * 3600)
    done = session.blocks_done
    tail = audio[done:]
    blocks = list(session.transcript_blocks)
    if len(tail) >= int(1.0 * SR):
        sse_broadcast("status", {"msg": f"transcribing last "
                                        f"{len(tail)/SR:.0f}s…"})
        t_tail = time.time()
        lang_t, text_t, items_t = engine.transcribe_with_timestamps(tail, SR)
        items_t = list(items_t or [])
        for it in items_t:
            it.start_time = round(it.start_time + done / SR, 2)
            it.end_time = round(it.end_time + done / SR, 2)
        blocks.append({"start": done / SR, "lang": lang_t, "text": text_t,
                       "items": items_t})
        timings["tail_s"] = round(time.time() - t_tail, 1)
    langs = [b["lang"] for b in blocks if b.get("lang")]
    try:
        from qwen_asr.inference.utils import merge_languages
        lang = merge_languages(langs) if langs else ""
    except ImportError:
        lang = max(set(langs), key=langs.count) if langs else ""
    text = ""
    for b in blocks:
        if b["text"]:
            text = join_text(text, b["text"])
    timestamps = [it for b in blocks for it in b["items"]]
    timings["transcription_s"] = round(time.time() - t0, 1)
    log.info("final transcript: %d chars in %.1fs (%d incremental blocks)",
             len(text), time.time() - t0, len(blocks))

    # build segments from aligner timestamps (word/char level -> merge to ~sentence lines)
    segs = []
    try:
        items = list(timestamps) if timestamps is not None else []
        for it in items:
            start = getattr(it, "start_time", None)
            end = getattr(it, "end_time", None)
            txt = str(getattr(it, "text", "")).strip()
            if start is None and isinstance(it, (tuple, list)) and len(it) >= 3:
                # fallback to tuple form
                start, end, txt = it[0], it[1], str(it[2]).strip()
            if start is None or end is None:
                continue
            segs.append(SpeakerSegment(float(start), float(end), txt))
    except Exception:
        log.exception("aligner timestamp parse failed; falling back to single segment")
        segs = []
    if not segs or sum(len(s.text) for s in segs) < len(text) // 2:
        # fallback: one big segment (no timestamps usable)
        segs = [SpeakerSegment(0.0, len(audio) / SR, text)]

    # merge tiny fragments into readable lines (~<=140 chars or ~8s)
    merged = []
    for s in segs:
        if not s.text:
            continue
        if merged and (len(merged[-1].text) + len(s.text) < 120 and
                       s.end - merged[-1].start < 9):
            merged[-1].end = s.end
            merged[-1].text = join_text(merged[-1].text, s.text)
        else:
            merged.append(SpeakerSegment(s.start, s.end, s.text))
    segs = merged

    # diarize (non-fatal — fall back to single speaker if it fails)
    sse_broadcast("status", {"msg": "diarizing speakers…"})
    t_diar = time.time()
    try:
        spk_segs = diarize(audio, SR, backend=DIAR_BACKEND)
        assign_speakers(spk_segs, segs)
    except Exception:
        log.exception("diarization failed; using single speaker")
        for s in segs:
            s.speaker = 0
    timings["diarization_s"] = round(time.time() - t_diar, 1)
    if session.abort_event.is_set():
        _finish_cancelled()
        return
    n_spk = max((s.speaker for s in segs), default=0) + 1

    # outputs
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    meeting_dir = os.path.join(OUTPUT_ROOT, f"meeting-{stamp}")
    _dup = 2
    while os.path.exists(meeting_dir):
        # two meetings finishing in the same second (e.g. --file + upload)
        # must not silently overwrite each other's artifacts
        meeting_dir = os.path.join(OUTPUT_ROOT, f"meeting-{stamp}-{_dup}")
        _dup += 1
    write_outputs(meeting_dir, lang, text, timestamps, segs)
    with open(os.path.join(meeting_dir, "audio.wav"), "wb") as f:
        sf.write(f, audio, SR, format="WAV", subtype="PCM_16")
    if live_utts:
        # the ≤1s-behind live transcript (issue #2): full utterance log
        with open(os.path.join(meeting_dir, "utterances.jsonl"), "w") as f:
            for u in live_utts:
                f.write(json.dumps(u, ensure_ascii=False) + "\n")

    # remember for the download endpoints + UI
    session.meeting_dir = meeting_dir
    session.final_segments = segs
    transcript_text = "\n".join(
        f"[{fmt_ts(s.start)}] Speaker {s.speaker + 1}: {s.text}" for s in segs)
    # summary language: trust the ASR-detected language when recognized
    # (script detection can't tell Spanish from French); fall back to script
    # detection on the transcript (handles mixed-language meetings)
    from summarize import detect_dominant_language, normalize_lang
    sum_lang = (session.summary_lang
                if getattr(session, "summary_lang", "auto") != "auto"
                else (normalize_lang(lang) or detect_dominant_language(transcript_text)))
    session.meta = {"Language": lang, "Duration": fmt_ts(len(audio) / SR),
                    "Speakers": n_spk}

    # persist session record so history survives restarts and is downloadable anytime
    _write_json(os.path.join(meeting_dir, "meta.json"), {
        "name": session.name or f"Meeting {stamp}",
        "created_at": session.created_at,
        "scenario": getattr(session, "scenario", None),
        "glossary": getattr(session, "glossary", "") or None,
        "language": lang,
        "summary_language": sum_lang,
        "duration_s": round(len(audio) / SR, 1),
        "speakers": n_spk,
        "timings": timings,
        "models": {"asr": engine.description,
                   "summary": f"{_summarize_mod.MODEL} @ {_summarize_mod.LMSTUDIO_URL}"},
        "live": ({"backend": session.live.backend.description,
                  "utterances": len(live_utts),
                  "speakers": (session.live.tracker.speaker_count
                               if session.live.tracker else 0),
                  "avg_commit_latency_s": session.live.stats.get("avg_latency"),
                  "dropped": session.live.stats.get("dropped", 0)}
                 if session.live else None),
        "segments": [{"start": s.start, "end": s.end, "text": s.text,
                      "speaker": s.speaker} for s in segs],
    })

    # final transcript to UI
    sse_broadcast("final", {
        "segments": [{"start": round(s.start, 2), "end": round(s.end, 2),
                      "text": s.text, "speaker": s.speaker} for s in segs],
        "speakers": n_spk,
        "dir": meeting_dir,
    })

    # summarize
    def do_summary():
        if session.abort_event.is_set():
            _finish_cancelled()
            return
        try:
            sse_broadcast("status", {"msg": f"summarizing with {_summarize_mod.MODEL} (this takes a while)…"})
            t_sum = time.time()
            from concurrent.futures import ThreadPoolExecutor, TimeoutError
            def _do_summarize():
                if not transcript_text.strip():
                    # a silent meeting is a clean "nothing to summarize", not
                    # an LLM round-trip that some backends 400 on
                    return ("_(no speech detected — nothing to summarize)_")
                return summarize(transcript_text, language=sum_lang,
                                 template=session.summary_template, length=session.summary_length,
                                 glossary=session.glossary or None)
            # NOTE: not a `with ThreadPoolExecutor(...)`: its __exit__ joins the
            # worker, which would block until the request finishes and make the
            # timeout below unobservable.
            executor = ThreadPoolExecutor(max_workers=1)
            try:
                future = executor.submit(_do_summarize)
                md = future.result(timeout=_summarize_mod.LMSTUDIO_TIMEOUT)
            except TimeoutError:
                raise RuntimeError(f"summarize timed out after {_summarize_mod.LMSTUDIO_TIMEOUT}s")
            except Exception as e:
                raise RuntimeError(f"summarize failed: {e}")
            finally:
                executor.shutdown(wait=False, cancel_futures=True)
            timings["summary_s"] = round(time.time() - t_sum, 1)
            # persist summary timing BEFORE writing the file so its header can include it
            try:
                with open(os.path.join(meeting_dir, "meta.json")) as f:
                    _m = json.load(f)
                _m["timings"] = timings
                _write_json(os.path.join(meeting_dir, "meta.json"), _m)
            except Exception:
                pass
            _write_summary_file(meeting_dir, md, lang, n_spk, len(audio) / SR, stamp,
                                session.summary_template, session.summary_length)
            # auto-name: if the user never named this session, derive a short name
            # from the summary's first content line (e.g. its opening sentence).
            _maybe_auto_name(meeting_dir, md)
            session.status = "done"
            sse_broadcast("status", {"msg": f"done → {meeting_dir}"})
        except Exception as e:
            log.exception("summary failed")
            session.status = "error"
            msg = str(e)
            sse_broadcast("status", {"msg": f"summary failed: {msg} (transcript saved)"})

    threading.Thread(target=do_summary, daemon=True).start()


def _maybe_auto_name(d: str, md_body: str):
    """If the session has no user-chosen name, set one from the summary's opening text.

    Skips section headers (## …) and takes the first real content line — for
    Chinese that's the start of 摘要; truncated to a short phrase.
    """
    try:
        with open(os.path.join(d, "meta.json")) as f:
            meta = json.load(f)
        if not (meta.get("name") or "").startswith("Meeting 20"):
            return  # user already named it
        for ln in md_body.splitlines():
            t = ln.strip()
            if not t or t.startswith("#") or t.startswith("- ") or t.startswith("|"):
                continue
            # placeholder lines for empty sections ("无", "(none)") make terrible names
            if t.strip("()（）.。_—- ").lower() in ("无", "none", "n/a", "na", "-",
                                                   "暂无", "nothing", "(none)",
                                                   "none identified",
                                                   "not identified"):
                continue
            name = re.sub(r"\s+", " ", t)
            # cut at the first sentence boundary so the name stays one short phrase
            for sep in ("。", ". ", "；", "; "):
                i = name.find(sep, 12)
                if i >= 0:
                    name = name[:i + (1 if sep == "。" else 0)]
                    break
            meta["name"] = name[:80]
            _write_json(os.path.join(d, "meta.json"), meta)
            log.info("auto-named session %r", meta["name"])
            return
    except Exception:
        pass  # naming is cosmetic — never fail the pipeline for it


def _write_summary_file(d, md_body, lang, n_spk, dur_s, stamp, template, length):
    """Write summary.md (header + body) and record the settings in meta.json."""
    from summarize import TEMPLATES
    tpl = TEMPLATES.get(template) or TEMPLATES["default"]
    header = (f"# Meeting summary — {stamp}\n\n"
              f"Language: {lang} · Template: {tpl['label_en']}\n"
              f"Duration: {fmt_ts(dur_s)}\nSpeakers: {n_spk}\n")
    # processing-time + model notes (from meta.json, if present)
    try:
        with open(os.path.join(d, "meta.json")) as f:
            m = json.load(f)
        t = m.get("timings") or {}
        bits = []
        if t.get("transcription_s"):
            bits.append(f"transcription {_fmt_secs(t['transcription_s'])}")
        if t.get("diarization_s"):
            bits.append(f"speaker separation {_fmt_secs(t['diarization_s'])}")
        if t.get("summary_s"):
            bits.append(f"summary {_fmt_secs(t['summary_s'])}")
        if bits:
            header += f"Processing: {' · '.join(bits)}\n"
        models = m.get("models") or {}
        if models.get("asr"):
            header += f"Transcribed by: {models['asr']}\n"
        if models.get("summary"):
            header += f"Summarized by: {models['summary']}\n"
    except Exception:
        pass
    with open(os.path.join(d, "summary.md"), "w") as f:
        f.write(f"{header}\n{md_body}\n")
    meta_path = os.path.join(d, "meta.json")
    try:
        with open(meta_path) as f:
            meta = json.load(f)
        meta["template"] = template
        meta["length"] = length
        _write_json(meta_path, meta)
    except Exception:
        pass


def _load_transcript_text(d):
    """Rebuild the transcript text from a session dir's meta.json segments."""
    try:
        with open(os.path.join(d, "meta.json")) as f:
            meta = json.load(f)
        return "\n".join(
            f"[{fmt_ts(s['start'])}] Speaker {s['speaker'] + 1}: {s['text']}"
            for s in meta.get("segments", []))
    except Exception:
        return ""


def _regenerate(d, template=None, length=None, language=None):
    """Re-run the summary for a session dir (current or history) with new
    settings. Returns False (without waiting) if another job holds the lock."""
    if not REGEN_LOCK.acquire(blocking=False):
        return False

    def work():
        try:
            sse_broadcast("status", {"msg": "regenerating summary…"})
            text = _load_transcript_text(d)
            if not text.strip():
                raise RuntimeError("no transcript found for this session")
            meta_glossary = None
            try:
                with open(os.path.join(d, "meta.json")) as f:
                    _meta0 = json.load(f)
                meta_lang = _meta0.get("language")
                meta_glossary = _meta0.get("glossary")   # regen with the session's hints
            except Exception:
                meta_lang = None
            from summarize import detect_dominant_language, normalize_lang
            if language and language != "auto":
                lang = language           # explicit user choice wins
            else:
                lang = normalize_lang(meta_lang) or detect_dominant_language(text)
            t0 = time.time()
            md = summarize(text, language=lang, template=template or "default",
                           length=length or "medium", glossary=meta_glossary)
            stamp = os.path.basename(d).replace("meeting-", "")
            try:
                with open(os.path.join(d, "meta.json")) as f:
                    meta = json.load(f)
                n_spk = meta.get("speakers", 1)
                dur_s = meta.get("duration_s", 0.0)
                timings = meta.setdefault("timings", {})
                timings["summary_s"] = round(time.time() - t0, 1)
                _write_json(os.path.join(d, "meta.json"), meta)
            except Exception:
                n_spk, dur_s = 1, 0.0
            _write_summary_file(d, md, lang, n_spk, dur_s, stamp,
                                template or "default", length or "medium")
            # a successful regeneration clears a stale error state (only for
            # the session this dir belongs to — never a live/unrelated one)
            with session.lock:
                if (session.status == "error" and session.meeting_dir and
                        os.path.abspath(session.meeting_dir) == os.path.abspath(d)):
                    session.status = "done"
            sse_broadcast("status", {"msg": "summary regenerated"})
        except Exception as e:
            log.exception("regenerate failed")
            with session.lock:
                # never stomp a healthy or live session with an old job's
                # failure — only mark error if this session's own summary broke
                if (session.meeting_dir and
                        os.path.abspath(session.meeting_dir) == os.path.abspath(d)
                        and session.status == "done"):
                    session.status = "error"
            sse_broadcast("status", {"msg": f"regeneration failed: {e}"})
        finally:
            REGEN_LOCK.release()

    threading.Thread(target=work, daemon=True).start()
    return True


REGEN_LOCK = threading.Lock()


# ---------------------------------------------------------------- routes

@app.route("/")
def index():
    """Operator console — what Seconded has always been at this address."""
    return app.send_static_file("index.html")


@app.route("/welcome")
def welcome():
    """Start page: pick the scenario for this room (Meeting / Church
    service / Class / …). Linked from the console; not a hard gate."""
    return app.send_static_file("start.html")


@app.route("/session")
def session_page():
    """Alias for the console (share-friendly, keeps ?scenario=…)."""
    return app.send_static_file("index.html")


@app.route("/captions")
def captions_page():
    """Read-only caption screen for a projector/TV (?to=<lang>&src=0&size=)."""
    return app.send_static_file("captions.html")


@app.route("/watch")
def watch_page():
    """Join page for a phone: language picker, then personal captions
    (?to=<lang> skips the picker, dub=1 plays the dubbed voice)."""
    return app.send_static_file("captions.html")


@app.route("/api/scenarios")
def api_scenarios():
    """Scenario presets for the start page (built-ins + user files)."""
    return jsonify({"scenarios": _scenarios.all_scenarios()})


def _share_base() -> str:
    """Base URL an audience device can actually reach: the LAN address, never
    localhost (guessing the IP is the #1 pairing dead-end)."""
    host = _lan_ip() or request.host.split(":")[0] or "127.0.0.1"
    port = request.host.split(":")[1] if ":" in request.host else ""
    scheme = "https" if request.is_secure else "http"
    return f"{scheme}://{host}" + (f":{port}" if port else "")


@app.route("/api/share")
def api_share():
    """Join URLs for the audience: one captions screen + one watch link per
    language, tokened when the server requires it (never typed by hand)."""
    from urllib.parse import quote
    base = _share_base()
    tok = f"&token={quote(AUTH_TOKEN)}" if AUTH_TOKEN else ""

    def url(path: str, *params: str) -> str:
        q = "".join(p for p in params if p)
        return f"{base}{path}" + (f"?{q[1:]}" if q else "")

    wanted = [c for c in (request.args.get("langs") or "").split(",") if c]
    active = list(session.trans_targets) or []
    langs = [c for c in wanted if c in _translate_mod.TARGET_LANGUAGES] or active
    watch = [{"lang": lang,
              "url": url("/watch", "&to=" + lang, "&dub=1", tok)}
             for lang in langs]
    if not watch:
        # translation not started yet (or stopped): phones can still follow
        # along — the picker asks for a language and reads the live state
        watch = [{"lang": None, "url": url("/watch", "&join=1", tok)}]
    return jsonify({
        "base": base, "tokenized": bool(AUTH_TOKEN),
        "console": url("/", *(["&scenario=" + session.scenario] if session.scenario else []) + [tok]),
        "captions": [{"lang": lang, "url": url("/captions", "&to=" + lang, tok)}
                     for lang in langs],
        "watch": watch,
        "source": url("/captions", "&src=1", tok),
        "langs": langs,
    })



@app.route("/api/qr")
def api_qr():
    """QR code (SVG) for one share URL — audience devices scan, never type.
    Needs the optional `segno` package; the UI falls back to plain links."""
    text = (request.args.get("text") or "")[:900]
    if not text:
        return jsonify(error="missing text parameter"), 400
    try:
        import io
        import segno
    except ImportError:
        return jsonify(error="QR support not installed on the server "
                             "(`pip install segno`)", fallback=text), 404
    buf = io.BytesIO()           # segno's SVG writer emits bytes, not str
    segno.make(text, error="m").save(buf, kind="svg")
    return Response(buf.getvalue(), mimetype="image/svg+xml",
                    headers={"Cache-Control": "no-cache"})


@app.route("/api/state")
def api_state():
    with session.lock:
        dur = session.total_samples / SR
        tpl, ln = session.summary_template, session.summary_length
        sl = session.summary_lang
        live_now = session.live           # authoritative while a meeting runs
    streaming = live_now is not None
    if not streaming:
        # idle view: what WOULD a new session use?
        streaming = _live_kind() != "off"
    return jsonify({"status": session.status, "duration": round(dur, 1),
                    "paused": bool(getattr(session, "paused", False)),
                    "scenario": getattr(session, "scenario", None),
                    "speakers": session.meta.get("Speakers", 0),
                    "template": tpl, "length": ln, "summary_lang": sl,
                    "translation": {"targets": list(session.trans_targets),
                                    "dubbing": sorted(session.tts_targets),
                                    "suggested": list(getattr(session, "trans_suggested", []))},
                    "realtime": {"streaming": bool(streaming),
                                 "dubbing": TTS_BACKEND not in ("", "off", "none")},
                    "models": {"asr": engine.description,
                               "summary": _summarize_mod.MODEL,
                               "summary_url": _summarize_mod.LMSTUDIO_URL,
                               "llm_setup": llm_setup.status()}})


def _apply_scenario(scen: dict):
    """Apply one scenario preset's defaults to the (fresh) session. Pure
    knob-setting: templates, glossary, suggested language pairs — nothing is
    started by it. Unknown template/length ids fall back to the session's."""
    from summarize import TEMPLATES, LENGTHS
    d = scen.get("defaults") or {}
    session.scenario = scen["id"]
    if d.get("template") in TEMPLATES:
        session.summary_template = d["template"]
    if d.get("length") in LENGTHS:
        session.summary_length = d["length"]
    sl = d.get("summary_lang")
    if sl and (sl == "auto" or sl in SUMMARY_LANGS):
        session.summary_lang = sl
    session.glossary = str(d.get("glossary") or "")[:4000]
    session.trans_suggested = [dict(p) for p in (d.get("trans") or [])]


@app.route("/start", methods=["POST"])
def start():
    data = request.get_json(silent=True) or {}
    scen = _scenarios.get(data["scenario"]) if data.get("scenario") else None
    with _xfer:
        if session.status == "live":
            return jsonify({"error": "already live"}), 409
        if session.status == "finalizing":
            # the finishing meeting still owns the shared state (status, buffers,
            # meeting dir); starting over mid-finalize used to corrupt both
            return jsonify({"error": "previous meeting is still processing — "
                                     "wait for it or stop it first"}), 409
        _reuse_session()
        if scen:
            _apply_scenario(scen)
        session.status = "loading"
    sse_broadcast("status", {"msg": "starting…"})

    def boot():
        try:
            # the incremental worker does live subtitles AND pre-transcribes
            # blocks so the post-meeting wait shrinks to tail + diarize + summary
            if LIVE_MODE == "final" or INCREMENTAL:
                if engine.model is None:
                    sse_broadcast("status", {"msg": f"loading ASR ({engine.description})…"})
                    engine.load_final()
            # model loading takes a while — the user may have cancelled or
            # started over in the meantime: never resurrect a replaced session
            if session.abort_event.is_set():
                if session.status == "loading":
                    _finish_cancelled()
                return
            if session.status != "loading":
                return
            # streaming live pipeline (issue #2); a failure here must not
            # sink the meeting — the batch worker still does the transcription
            live_pl = None
            try:
                live_pl = _start_live_pipeline()
            except Exception as e:
                log.warning("live pipeline failed to start", exc_info=True)
                sse_broadcast("status", {"msg": f"live ASR disabled: {e}"})
            # LIVE_MODE == None → no live subtitles, just buffer audio
            # publish every per-session state BEFORE flipping status: /end
            # that lands between the two used to see a stale worker_done
            session.live = live_pl
            if LIVE_MODE is not None or INCREMENTAL:
                session.worker_done.clear()
            session.status = "live"
            sse_broadcast("status", {"msg": "listening — stream audio to /ingest"})
            if LIVE_MODE is not None or INCREMENTAL:
                threading.Thread(target=worker_loop, daemon=True).start()
                _restart_translation()
                _ensure_live_translator()
        except Exception as e:
            log.exception("boot failed")
            session.status = "error"
            sse_broadcast("status", {"msg": f"startup error: {e}"})

    threading.Thread(target=boot, daemon=True).start()
    return jsonify({"ok": True})


@app.route("/ingest", methods=["POST"])
def ingest():
    if session.status != "live":
        return jsonify({"error": f"not live (status={session.status})"}), 409
    if session.paused:
        # paused (worship song, prayer, break): the stream keeps flowing so a
        # resume is instant, but nothing is recorded — the record simply
        # cuts, like someone stopping the tape
        return "", 204
    pcm = request.get_data(cache=False)
    if not pcm:
        return jsonify({"error": "empty body"}), 400
    if len(pcm) % 2:
        return jsonify({"error": "body must be whole s16le samples (even byte count)"}), 400
    arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    session.push_arr(arr)
    pl = session.live
    if pl is not None:
        pl.feed(arr)       # never blocks: segmentation + queue only
    return "", 204


@app.route("/pause", methods=["POST"])
def pause():
    """Stop recording without ending the session (songs, prayer, breaks)."""
    if session.status != "live":
        return jsonify({"error": f"not live (status={session.status})"}), 409
    if not session.paused:
        session.paused = True
        sse_broadcast("paused", {"paused": True})
        sse_broadcast("status", {"msg": "paused — nothing is being recorded"})
    return jsonify({"ok": True, "paused": True})


@app.route("/resume", methods=["POST"])
def resume():
    if session.status != "live":
        return jsonify({"error": f"not live (status={session.status})"}), 409
    if session.paused:
        session.paused = False
        sse_broadcast("paused", {"paused": False})
        sse_broadcast("status", {"msg": "recording again"})
    return jsonify({"ok": True, "paused": False})


def _mkcert_caroot():
    """Where mkcert keeps its local CA (mkcert -CAROOT). The path is NOT
    portable: macOS uses ~/Library/Application Support, Linux ~/.local/share,
    Windows %LOCALAPPDATA% — hardcoding one broke /rootca on macOS."""
    try:
        bin_ = shutil.which("mkcert")
        if bin_:
            r = subprocess.run([bin_, "-CAROOT"], capture_output=True, text=True,
                               timeout=5)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        cands = [os.path.join(home, "Library", "Application Support", "mkcert")]
    elif os.name == "nt":
        cands = [os.path.join(os.environ.get("LOCALAPPDATA", ""), "mkcert")]
    else:
        cands = [os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")]
    cands.append(os.path.join(home, ".local", "share"))
    for c in cands:
        if c and os.path.exists(os.path.join(c, "rootCA.pem")):
            return c
    return None


CERT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "certs")


def _cert_covers(crt: str, host_ip: str) -> bool:
    """True when cert.pem lists host_ip among its IP subjectAltNames — certs
    embed the LAN IP, so one generated before a DHCP change means browser
    name-mismatch warnings. Parsing needs `cryptography`; anything we cannot
    check stays in place (never regenerate on a hunch)."""
    try:
        from cryptography import x509
        with open(crt, "rb") as f:
            cert = x509.load_pem_x509_certificate(f.read())
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        return host_ip in [str(ip) for ip in san.value.iterate(x509.IPAddresses)]
    except Exception:
        return True


def _selfsigned_cert(crt: str, key: str, host_ip: str):
    """Self-signed certificate generated in pure Python (`cryptography` ships
    wheels, so this is why a bare Windows install needs no openssl/mkcert at
    all). The cert signs itself, so /rootca can offer it as the certificate a
    device installs to skip the warning. Returns (crt, key) or None."""
    try:
        import ipaddress
        from datetime import timedelta, timezone
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        log.warning("no mkcert/openssl and the cryptography package is missing — "
                    "staying HTTP-only (mic capture on this computer still "
                    "works); install mkcert or run `pip install cryptography` "
                    "to enable HTTPS")
        return None
    key_obj = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "seconded")])
    now = datetime.now(timezone.utc)
    sans = [x509.DNSName("localhost")]
    for ip in ("127.0.0.1", host_ip):
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(ip)))
        except ValueError:
            pass
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key_obj.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key_obj, hashes.SHA256()))
    with open(key, "wb") as f:
        f.write(key_obj.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption()))
    try:
        os.chmod(key, 0o600)        # private key — best effort (no-op on Windows)
    except OSError:
        pass
    with open(crt, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    log.info("generated a self-signed cert in pure Python (valid 10 years) — "
             "devices that install it via /rootca show no warning")
    return crt, key


def _https_cert():
    """(cert, key) for --https-port, or None. HTTPS is opt-in and nothing
    here may be fatal: on any failure the caller continues HTTP-only. Tries,
    in order: the existing cert (unless this machine's LAN IP changed),
    mkcert (local CA clients can trust — no browser warnings), openssl, then
    a pure-Python self-signed cert, so even a stock Windows machine gets
    HTTPS without installing anything."""
    cert_dir = CERT_DIR
    crt, key = os.path.join(cert_dir, "cert.pem"), os.path.join(cert_dir, "key.pem")
    host_ip = _lan_ip() or "127.0.0.1"
    if os.path.exists(crt) and os.path.exists(key):
        if _cert_covers(crt, host_ip):
            return crt, key
        log.info("LAN address changed — regenerating the HTTPS certificate")
        for p in (crt, key):
            try:
                os.remove(p)
            except OSError:
                pass
    try:
        os.makedirs(cert_dir, exist_ok=True)
        # 1. mkcert: signed by a local CA clients can trust (no scary warnings)
        mkcert_bin = shutil.which("mkcert") or os.path.expanduser("~/.local/bin/mkcert")
        if os.path.exists(mkcert_bin):
            r = subprocess.run([mkcert_bin, host_ip, "localhost", "127.0.0.1"],
                               cwd=cert_dir, capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            if r.returncode == 0:
                pems = [f for f in os.listdir(cert_dir)
                        if f.endswith(".pem") and not f.endswith("-key.pem")
                        and f != "cert.pem"]
                if pems:
                    newest = max(pems, key=lambda f: os.path.getmtime(os.path.join(cert_dir, f)))
                    cand_crt = os.path.join(cert_dir, newest)
                    cand_key = os.path.join(cert_dir, newest[:-4] + "-key.pem")
                    if os.path.exists(cand_key):
                        shutil.copyfile(cand_crt, crt)
                        shutil.copyfile(cand_key, key)
                        log.info("generated mkcert certificate (locally-trusted CA)")
                        return crt, key
        # 2. openssl when it happens to be there (shipped on macOS, rare on Windows)
        if shutil.which("openssl"):
            r = subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", key, "-out", crt, "-days", "3650", "-subj", "/CN=seconded",
                 "-addext", f"subjectAltName=DNS:localhost,IP:{host_ip},IP:127.0.0.1"],
                capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode == 0 and os.path.exists(crt) and os.path.exists(key):
                log.info("generated self-signed cert via openssl (valid 10 years)")
                return crt, key
            log.warning("openssl certificate generation failed: %s",
                        (r.stderr or "").strip()[-200:] or "unknown error")
        # 3. no external binaries at all — the stock-Windows case
        return _selfsigned_cert(crt, key, host_ip)
    except Exception:
        log.exception("HTTPS certificate setup failed — continuing HTTP-only")
        return None


@app.route("/rootca")
def rootca():
    """Serve the certificate clients should install to trust this server:
    the mkcert root CA when present, else our own self-signed certificate
    (it signs itself, so trusting it silences the warning too). Public
    information only — the private key never leaves this machine.

    One-time per device: download this file and install it into your OS/browser
    trusted store — after that, https://<ip>:8766 shows no security warning.
    """
    caroot = _mkcert_caroot()
    ca_path = os.path.join(caroot, "rootCA.pem") if caroot else ""
    if ca_path and os.path.exists(ca_path) and os.access(ca_path, os.R_OK):
        with open(ca_path, "rb") as f:
            data = f.read()
        return Response(data, mimetype="application/x-pem-file",
                        headers={"Content-Disposition": 'attachment; filename="seconded-rootCA.pem"'})
    own = os.path.join(CERT_DIR, "cert.pem")
    if os.path.exists(own) and os.access(own, os.R_OK):
        with open(own, "rb") as f:
            data = f.read()
        return Response(data, mimetype="application/x-pem-file",
                        headers={"Content-Disposition": 'attachment; filename="seconded-selfsigned.pem"'})
    return ("This server has no HTTPS certificate to install (HTTPS is off or "
            "failed to start — the server keeps running HTTP-only). Mic capture "
            "works on http://localhost anyway; see the README for the rest.", 404,
            {"Content-Type": "text/plain"})


@app.route("/end", methods=["POST"])
def end():
    with _xfer:
        if session.status != "live":
            return jsonify({"error": f"not live (status={session.status})"}), 409
        session.status = "finalizing"
    sse_broadcast("status", {"msg": "meeting ended — processing…"})
    threading.Thread(target=final_pass, daemon=True).start()
    return jsonify({"ok": True})


@app.route("/api/templates")
def api_templates():
    """Summary template + length options for the UI (hidden ones excluded)."""
    from summarize import TEMPLATES, LENGTHS, LANG_NAMES
    return jsonify({
        "templates": [{"id": k, "label": v["label_en"]}
                      for k, v in TEMPLATES.items() if not v.get("hidden")],
        "lengths":   [{"id": k, "label": v["label_en"]} for k, v in LENGTHS.items()],
        "summary_langs": [{"id": k, "label": LANG_NAMES[k]} for k in SUMMARY_LANGS],
        "defaults":  {"template": "action",
                      "length": next((k for k, v in LENGTHS.items() if v.get("default")),
                                     "medium"),
                      "language": "auto"},
    })


@app.route("/api/tiers")
def api_tiers():
    """Model-bundle tiers (issue #1): registry + detected hardware + which
    tier this server is running. The live-path models behind most slots land
    in later phases; this endpoint lets tooling/UI stay ahead of them."""
    hw = tiers.detect_hardware()
    return jsonify({"hardware": hw, "suggested": tiers.auto_tier(hw),
                    "active": ACTIVE_TIER,
                    "tiers": [tiers.describe(t) for t in tiers.TIER_ORDER]})


@app.route("/api/live")
def api_live():
    """Live streaming pipeline state (issue #2): backend, utterance count,
    measured commit latency (end-of-speech → committed utterance)."""
    pl = session.live
    if pl is None:
        kind = _live_kind()
        return jsonify({"enabled": kind != "off", "running": False,
                        "configured": kind})
    return jsonify({"enabled": True, **pl.snapshot()})


@app.route("/api/settings", methods=["POST"])
def api_settings():
    """Save summary template/length/language for the current session (applied
    on next run/regen)."""
    data = request.get_json(silent=True) or {}
    from summarize import TEMPLATES, LENGTHS
    lang_ok = set(SUMMARY_LANGS) | {"auto"}
    with session.lock:
        if "template" in data and data["template"] in TEMPLATES:
            session.summary_template = data["template"]
        if "length" in data and data["length"] in LENGTHS:
            session.summary_length = data["length"]
        if "language" in data and data["language"] in lang_ok:
            session.summary_lang = data["language"]
        return jsonify({"ok": True, "template": session.summary_template,
                        "length": session.summary_length,
                        "language": session.summary_lang})


@app.route("/api/translate", methods=["GET", "POST"])
def api_translate():
    """Live translation: GET reads the state, POST manages ACTIVE TARGETS.

    POST {"enabled": true, "source": "auto"|<code>, "target": <code>,
          "replace": false, "glossary": "...", "dub": false}
        add one target language (a room can run English AND Korean at once);
        replace=true swaps the whole language set; glossary (terminology
        hints) applies from the next utterance onward.
    POST {"remove_target": <code>}  drop one language.
    POST {"enabled": false}         drop all of them.
    Live translation runs during a live session only; for finished/history
    sessions the UI calls /api/translate/text on the whole transcript instead.
    """
    if request.method == "GET":
        first = next(iter(session.translators.values()), None)  # read once
        cfgs = list(session.trans_targets.values())
        return jsonify({"enabled": bool(cfgs),
                        "config": cfgs[0] if cfgs else None,   # primary (legacy)
                        "active": cfgs,
                        "glossary": session.glossary,
                        "dubbing": sorted(session.tts_targets),
                        "available": _translate_mod.is_available(),
                        "streaming": first.snapshot() if first else None,
                        "targets": [{"id": k, "name": v}
                                    for k, v in _translate_mod.TARGET_LANGUAGES.items()]})
    data = request.get_json(silent=True) or {}
    keys = set(data)
    glossary = data.pop("glossary", None)
    if glossary is not None:
        glossary = str(glossary)[:4000]
        if glossary != session.glossary:
            session.glossary = glossary
            if session.translators:
                # streaming translators baked the old hints into their system
                # prompt — rebuild the lanes so the new ones take effect now
                _stop_translation_lane(timeout=3)
                _ensure_live_translator()
        if keys == {"glossary"}:
            return jsonify({"ok": True, "glossary": session.glossary})
    if data.get("remove_target"):
        target = data["remove_target"]
        if target not in _translate_mod.TARGET_LANGUAGES:
            return jsonify({"error": f"unsupported target language: {target}"}), 400
        _disable_translation_target(target, reason="off", timeout=3)
        return jsonify({"ok": True, "active": list(session.trans_targets)})
    if not data.get("enabled"):
        with session.lock:
            session.trans_targets.clear()
            session.tts_targets.clear()
            _sync_tts_enabled()
        _stop_translation_lane(timeout=3)   # request thread: joining is fine
        sse_broadcast("translation_off", {"reason": "off",
                                          "target": None})
        return jsonify({"ok": True, "enabled": False})
    target = data.get("target")
    if target not in _translate_mod.TARGET_LANGUAGES:
        return jsonify({"error": f"unsupported target language: {target}"}), 400
    if not _translate_mod.is_available():
        return jsonify({"error": "no text backend configured for translation"}), 409
    err = _translate_mod.probe()
    if err:
        # fail the click now, not the meeting: an actionable message beats a
        # silent lane that dies with "connection error" mid-Zoom
        st = llm_setup.status()
        if st["phase"] in llm_setup.BUSY_PHASES:
            hint = (f"local LLM setup in progress ({st['detail']}) — try "
                    "again in a moment")
        elif st["phase"] == "failed":
            hint = ("local LLM setup failed — run `seconded doctor`, or "
                    "start LM Studio / Ollama / llama-server and retry")
        else:
            hint = ("start your LLM server (LM Studio / llama-server / "
                    "Ollama) and try again; `seconded doctor` checks this")
        return jsonify({"error": err + " — " + hint}), 409
    source = data.get("source") or "auto"
    if source != "auto" and source not in _translate_mod.TARGET_LANGUAGES:
        return jsonify({"error": f"unsupported source language: {source}"}), 400
    if source == target:
        return jsonify({"error": "source and target language are the same"}), 400
    if data.get("replace"):
        with session.lock:
            session.trans_targets.clear()
            session.tts_targets.clear()
            _sync_tts_enabled()
        _stop_translation_lane(timeout=3)
    with session.lock:
        if target not in session.trans_targets:
            session.trans_done[target] = 0    # new target: translate from the top
            session.trans_fail[target] = 0
        session.trans_targets[target] = {"source": source, "target": target}
        if data.get("dub"):
            session.tts_targets.add(target)
            _sync_tts_enabled()
    _restart_translation()
    _ensure_live_translator()
    return jsonify({"ok": True, "enabled": True, "config": {"source": source, "target": target},
                    "active": list(session.trans_targets),
                    "dubbing": sorted(session.tts_targets)})


@app.route("/api/tts", methods=["GET", "POST"])
def api_tts():
    """Server-side dubbing audio (issue #3): GET reads state, POST
    {"enabled": bool, "target": <code>?} toggles synthesis for this session.
    Dubbing follows a language: without `target` the primary translation
    language is used. Requires the server to run with --tts-backend (browser
    speechSynthesis remains the client-side fallback when it does not)."""
    if request.method == "GET":
        return jsonify({"enabled": bool(session.tts_enabled and _TTS),
                        "targets": sorted(session.tts_targets),
                        "configured": TTS_BACKEND,
                        "backend": _TTS.description if _TTS else None})
    data = request.get_json(silent=True) or {}
    want = bool(data.get("enabled"))
    target = data.get("target") or next(iter(session.trans_targets), None)
    if want:
        if target not in session.trans_targets:
            return jsonify({"error": "dubbing needs an active translation "
                                     "language (start translating first)"}), 409
        if _TTS is None and _TTS_LOCK.locked():
            # auto model still downloading/loading in the background: accept
            # the opt-in now, dubbing starts as soon as it's ready (sentences
            # before that are skipped, like any mid-meeting enable)
            session.tts_targets.add(target)
            _sync_tts_enabled()
            return jsonify({"ok": True, "enabled": True, "loading": True,
                            "target": target})
        if not _ensure_tts(force=True):
            return jsonify({"error": "no server TTS configured "
                                     "(--tts-backend sherpa|http|fake)"}), 409
        session.tts_targets.add(target)
    elif target:
        session.tts_targets.discard(target)
    else:
        session.tts_targets.clear()
    _sync_tts_enabled()
    return jsonify({"ok": True, "enabled": bool(session.tts_targets),
                    "targets": sorted(session.tts_targets),
                    "backend": _TTS.description if _TTS else None})


@app.route("/api/tts/<fn>")
def api_tts_file(fn):
    """Serve one dubbing clip generated during the live session."""
    path = _TTS_FILES.get(fn)
    if not path or not os.path.isfile(path):
        return jsonify(error="not found"), 404
    return send_file(path, mimetype="audio/wav", max_age=3600)


# --------------------------------------------------- voice profiles (issue #4)

@app.route("/api/voices", methods=["GET", "POST"])
def api_voices():
    """Pre-enrolled voice profiles (issue #4). GET lists them (never the
    embeddings). POST multipart {name, consent:"true", allow_live?, file}
    enrolls one — the enrollment recording IS the consent artifact, so an
    un-ticked consent box is a hard 400. Dubbing only ever uses these."""
    if request.method == "GET":
        return jsonify({"profiles": _voices.list_profiles(),
                        "embedder_available": _voices.embedder_available(),
                        "dir": _voices.voices_dir()})
    name = (request.form.get("name") or "").strip().lower()
    if not _voices.valid_name(name):
        return jsonify(error="invalid voice name (1-48 chars: letters, "
                             "digits, space _ . -)"), 400
    if (request.form.get("consent") or "").lower() not in ("1", "true", "yes", "on"):
        return jsonify(error="consent required: the person being enrolled "
                             "must have agreed (their voice is only ever "
                             "used for dubbing they enabled)"), 400
    f = request.files.get("file")
    if not f:
        return jsonify(error="missing audio file (field 'file')"), 400
    if not _voices.embedder_available():
        return jsonify(error="no speaker embedder available on the server "
                             "(install speechbrain or resemblyzer)"), 409
    fd, tmp = tempfile.mkstemp(suffix=os.path.splitext(f.filename or "a.wav")[1] or ".wav")
    with os.fdopen(fd, "wb") as out:
        f.save(out)
    try:
        wav = _voice_load_wav(tmp, is_temp=True)
        profile = _voices.enroll(
            name, wav, SR, consent_method="enrollment-recording",
            allow_live=(request.form.get("allow_live", "true") or "true"
                        ).lower() not in ("0", "false", "no"))
        return jsonify(profile), 201
    except ValueError as e:
        return jsonify(error=str(e)), 400
    except Exception as e:
        log.exception("voice enrollment failed")
        return jsonify(error=str(e)), 500
    finally:
        for p in {tmp}:
            try: os.unlink(p)
            except OSError: pass


def _voice_load_wav(path: str, is_temp: bool = False) -> np.ndarray:
    """Any audio/video container -> mono 16 kHz float32 (ffmpeg when needed).
    `is_temp` uploads are deleted once their audio is in memory (repo rule:
    temp files die as soon as they're parsed)."""
    orig = path
    if os.path.splitext(path)[1].lower() not in (".wav", ".flac", ".ogg"):
        path = extract_audio(path)     # mono 16 kHz WAV
    try:
        data, sr = sf.read(path, dtype="float32")
    finally:
        if is_temp:
            try: os.unlink(orig)
            except OSError: pass
        if path != orig:
            try: os.unlink(path)
            except OSError: pass
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sr != SR:
        import scipy.signal as sig
        data = sig.resample_poly(data, SR, sr).astype(np.float32)
    return np.asarray(data, np.float32)


@app.route("/api/voices/harvest", methods=["POST"])
def api_voices_harvest():
    """Enroll from the speaker's own past meeting: cut the cleanest segment
    of one diarized speaker out of a finished meeting's audio.wav. Clicking
    this is the explicit confirmation — recorded as the consent method."""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip().lower()
    if not _voices.valid_name(name):
        return jsonify(error="invalid voice name"), 400
    if not _voices.embedder_available():
        return jsonify(error="no speaker embedder available on the server "
                             "(install speechbrain or resemblyzer)"), 409
    d = os.path.realpath(os.path.join(OUTPUT_ROOT,
                                      os.path.basename(str(data.get("dir") or ""))))
    wav_path = os.path.join(d, "audio.wav")
    if not d.startswith(os.path.realpath(OUTPUT_ROOT)) or not os.path.isfile(wav_path):
        return jsonify(error="meeting dir not found"), 404
    try:
        start, end = float(data.get("start") or 0), float(data.get("end") or 0)
    except (TypeError, ValueError):
        return jsonify(error="start/end must be numbers"), 400
    audio = _voice_load_wav(wav_path)
    seg = audio[int(max(0, start) * SR):int(max(0, end) * SR)]
    if (data.get("consent") is not True):
        return jsonify(error="consent required"), 400
    try:
        profile = _voices.enroll(name, seg, SR, consent_method="harvest-confirmed",
                                 allow_live=bool(data.get("allow_live", True)))
        return jsonify(profile), 201
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.route("/api/voices/<name>", methods=["POST", "DELETE"])
def api_voice_one(name):
    """POST {"allow_live": bool} toggles live dubbing; DELETE removes the
    profile (clip + embedding + consent record) for good."""
    if request.method == "DELETE":
        return (jsonify({"ok": True}) if _voices.delete(name)
                else (jsonify(error="not found"), 404))
    data = request.get_json(silent=True) or {}
    p = _voices.set_allow_live(name, bool(data.get("allow_live", True)))
    if p is None:
        return jsonify(error="not found"), 404
    return jsonify(p)


@app.route("/api/translate/text", methods=["POST"])
def api_translate_text():
    """One-off translation of arbitrary text (post-meeting full-transcript
    view). Body: {text, source?, target}. Returns {translated}."""
    data = request.get_json(silent=True) or {}
    target = data.get("target")
    if target not in _translate_mod.TARGET_LANGUAGES:
        return jsonify({"error": f"unsupported target language: {target}"}), 400
    text = str(data.get("text") or "")[:200000]
    if not text.strip():
        return jsonify({"translated": ""})
    if not _translate_mod.is_available():
        return jsonify({"error": "no text backend configured for translation"}), 409
    try:
        out = _translate_mod.translate(text, source=data.get("source") or "auto",
                                       target=target)
    except Exception as e:
        log.exception("text translation failed")
        return jsonify({"error": str(e)}), 502
    if out is None:
        return jsonify({"error": "translation backend busy — try again"}), 429
    return jsonify({"translated": out})


@app.route("/regenerate", methods=["POST"])
def regenerate_current():
    """Re-run the summary for the current session with (possibly new) settings."""
    data = request.get_json(silent=True) or {}
    from summarize import TEMPLATES, LENGTHS
    if "template" in data and data["template"] in TEMPLATES:
        session.summary_template = data["template"]
    if "length" in data and data["length"] in LENGTHS:
        session.summary_length = data["length"]
    d = session.meeting_dir
    if not d or not os.path.isdir(d):
        return jsonify({"ok": False, "error": "no finished session to regenerate"}), 409
    ok = _regenerate(d, template=session.summary_template,
                     length=session.summary_length,
                     language=session.summary_lang)
    return (jsonify({"ok": True}), 202 if ok else
            (jsonify({"ok": False, "error": "another regeneration is already running"}), 409))


@app.route("/reset", methods=["POST"])
def reset():
    """Abandon the current session and go back to idle (no final pass)."""
    with _xfer:
        if session.status == "finalizing":
            return jsonify({"error": "a final pass is running — wait for it or use End"}), 409
        if session.status in ("live", "loading"):
            # flip status first so ingest/worker_loop stop touching it, then clear
            session.status = "idle"
        _reuse_session()
    sse_broadcast("status", {"msg": "reset — ready for a new session"})
    return jsonify({"ok": True})


@app.route("/cancel", methods=["POST"])
def cancel():
    """Force-stop the current processing (final pass / upload pipeline).

    The worker notices the flag at its next checkpoint and stops without
    writing artifacts. Safe to call from any state; no-op when idle.
    """
    with _xfer:
        if session.status in ("finalizing", "loading"):
            session.abort_event.set()
            msg = "cancelling — stopping processing…"
        elif session.status == "live":
            # end the capture and discard everything (no final pass)
            _reuse_session()
            msg = "cancelled — nothing was processed"
        else:
            return jsonify({"error": f"nothing to cancel (status={session.status})"}), 409
    sse_broadcast("status", {"msg": msg})
    return jsonify({"ok": True})


# ---------------------------------------------------------------- upload

def extract_audio(src_path: str) -> str:
    """Extract mono 16kHz WAV from any audio/video container via ffmpeg."""
    if shutil.which("ffmpeg") is None:
        # stock Windows has no ffmpeg — say so instead of a cryptic WinError 2
        raise RuntimeError(
            "ffmpeg not found on PATH — install it to upload audio/video "
            "(Windows: `winget install ffmpeg`, macOS: `brew install ffmpeg`, "
            "Linux: `apt install ffmpeg`) and restart the server")
    fd, out = tempfile.mkstemp(suffix=".wav", prefix="ma_upload_")
    os.close(fd)
    cmd = ["ffmpeg", "-y", "-i", src_path, "-vn", "-ac", "1", "-ar", str(SR),
           "-c:a", "pcm_s16le", out]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(out):
        try: os.unlink(out)
        except OSError: pass
        raise RuntimeError(f"ffmpeg failed: {r.stderr.strip().splitlines()[-1] if r.stderr else 'unknown'}")
    return out


@app.route("/upload", methods=["POST"])
def upload():
    """Upload an audio/video file; run the full pipeline on it."""
    if session.status in ("live", "loading", "finalizing"):
        return jsonify({"error": f"busy (status={session.status})"}), 409
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "no file field"}), 400
    name = os.path.basename(f.filename)
    suffix = os.path.splitext(name)[1][:10]   # extension hint for ffmpeg only
    fd, tmp_in = tempfile.mkstemp(suffix=suffix, prefix="ma_up_")
    os.close(fd)
    f.save(tmp_in)

    def work():
        try:
            sse_broadcast("status", {"msg": f"upload: extracting audio from {name}…"})
            wav_path = extract_audio(tmp_in)
            if session.abort_event.is_set():
                _finish_cancelled()
                return
            # long files: sparse live lines (every 60s of audio) so we don't double the work
            run_file(wav_path, source_name=name, live_step_s=60)
        except Exception as e:
            log.exception("upload pipeline failed")
            session.status = "error"
            sse_broadcast("status", {"msg": f"upload failed: {e}"})
        finally:
            for p in (tmp_in,):
                try: os.unlink(p)
                except OSError: pass

    threading.Thread(target=work, daemon=True).start()
    return jsonify({"ok": True, "name": name})


# ---------------------------------------------------------------- history & downloads

def _load_session_dir(d):
    """Load a persisted session dir into (segments, meta). Returns None if unusable."""
    mp = os.path.join(d, "meta.json")
    if not os.path.exists(mp):
        return None
    try:
        with open(mp) as f:
            m = json.load(f)
        segs = [SpeakerSegment(s["start"], s["end"], s["text"]) for s in m.get("segments", [])]
        # re-attach speaker ids (stored per segment)
        for i, s in enumerate(segs):
            s.speaker = m["segments"][i].get("speaker", 0)
        meta = {"Language": m.get("language"), "Duration": fmt_ts(m.get("duration_s", 0)),
                "Speakers": m.get("speakers")}
        return segs, meta, m
    except Exception:
        log.exception("failed to load session %s", d)
        return None


def _list_history():
    """All completed sessions (dirs with meta.json), newest first."""
    out = []
    if not os.path.isdir(OUTPUT_ROOT):
        return out
    for entry in sorted(os.listdir(OUTPUT_ROOT), reverse=True):
        d = os.path.join(OUTPUT_ROOT, entry)
        mp = os.path.join(d, "meta.json")
        if not (os.path.isdir(d) and os.path.exists(mp)):
            continue
        try:
            with open(mp) as f:
                m = json.load(f)
        except Exception:
            continue
        out.append({
            "dir": entry,
            "name": m.get("name", entry),
            "created_at": m.get("created_at"),
            "language": m.get("language"),
            "duration_s": m.get("duration_s"),
            "speakers": m.get("speakers"),
            "template": m.get("template", "default"),
            "length": m.get("length", "medium"),
            "has_summary": os.path.exists(os.path.join(d, "summary.md")),
        })
    return out


@app.route("/api/history")
def api_history():
    hist = _list_history()
    # mark the live/current session if it's done and on disk
    for h in hist:
        h["current"] = (session.meeting_dir and os.path.basename(session.meeting_dir) == h["dir"])
    return jsonify({"sessions": hist})


@app.route("/api/session/name", methods=["POST"])
def api_set_name_current():
    """Rename the CURRENT (in-memory) session — body: {"name": ...}."""
    body = request.get_json(silent=True) or {}
    if "name" in body:
        session.name = str(body["name"]).strip()[:120] or None
    return jsonify({"ok": True, "name": session.name})


@app.route("/history/<dir>/rename", methods=["POST"])
def history_rename(dir):
    """Rename a past session (stored in its meta.json)."""
    d = os.path.join(OUTPUT_ROOT, os.path.basename(dir))
    mp = os.path.join(d, "meta.json")
    if not os.path.isdir(d) or not os.path.exists(mp):
        return jsonify({"error": "session not found"}), 404
    body = request.get_json(silent=True) or {}
    new_name = str(body.get("name", "")).strip()[:120]
    if not new_name:
        return jsonify({"error": "empty name"}), 400
    try:
        with open(mp) as f:
            meta = json.load(f)
        meta["name"] = new_name
        _write_json(mp, meta)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    return jsonify({"ok": True, "name": new_name})


@app.route("/history/<dir>", methods=["DELETE"])
def history_delete(dir):
    """Delete a past session and all its files (transcript, summary, audio)."""
    d = os.path.join(OUTPUT_ROOT, os.path.basename(dir))
    if not os.path.isdir(d) or not os.path.exists(os.path.join(d, "meta.json")):
        return jsonify({"error": "session not found"}), 404
    # never delete the session that is currently being processed/viewed as current
    if session.meeting_dir and os.path.realpath(session.meeting_dir) == os.path.realpath(d):
        return jsonify({"error": "this is the active session — end or cancel it first"}), 409
    shutil.rmtree(d, ignore_errors=True)
    log.info("deleted session %s", dir)
    return jsonify({"ok": True})


def _read_summary(d):
    p = os.path.join(d, "summary.md")
    if os.path.exists(p):
        with open(p) as f:
            return f.read()
    return ""


def _fmt_secs(s):
    """12.3 -> '12 s'; 75 -> '1 min 15 s'."""
    try:
        s = float(s)
    except (TypeError, ValueError):
        return None
    if s < 60:
        return f"{s:.0f} s" if s >= 10 else f"{s:.1f} s"
    m, r = divmod(int(round(s)), 60)
    return f"{m} min {r} s"


def _report_meta(d):
    """Display meta for reports: language/duration/speakers + processing time + models.

    Read fresh from the session's meta.json so timing/model notes are always
    current (summary_s is added after the transcript already exists).
    """
    try:
        with open(os.path.join(d, "meta.json")) as f:
            m = json.load(f)
    except Exception:
        return {}
    out = {
        "Language": m.get("language"),
        "Duration": fmt_ts(m.get("duration_s", 0)),
        "Speakers": m.get("speakers"),
    }
    t = m.get("timings") or {}
    bits = []
    if t.get("transcription_s"):
        bits.append(f"transcription {_fmt_secs(t['transcription_s'])}")
    if t.get("diarization_s"):
        bits.append(f"speaker separation {_fmt_secs(t['diarization_s'])}")
    if t.get("summary_s"):
        bits.append(f"summary {_fmt_secs(t['summary_s'])}")
    if bits:
        out["Processing"] = " · ".join(bits) + f"  (audio {out['Duration']})"
    models = m.get("models") or {}
    if models.get("asr"):
        out["Transcribed by"] = models["asr"]
    if models.get("summary"):
        out["Summarized by"] = models["summary"]
    return {k: v for k, v in out.items() if v}


@app.route("/download/<kind>")
def download(kind):
    """Download artifacts for the CURRENT session.

    kinds: transcript, summary, combined  (each with ?format=md|pdf)
           vtt, audio.wav                 (fixed formats)
    """
    if not session.meeting_dir or not session.final_segments:
        return jsonify({"error": "no completed meeting yet"}), 404
    d = session.meeting_dir
    segs = session.final_segments
    meta = _report_meta(d)
    summary = _read_summary(d)
    fmt = request.args.get("format", "md").lower()

    if kind in ("transcript", "summary", "combined"):
        return _render_doc(kind, segs, summary, meta, d, fmt, base_name="meeting")
    if kind == "vtt":
        p = os.path.join(d, "transcript.vtt")
        if not os.path.exists(p):
            return jsonify({"error": "vtt not ready"}), 404
        with open(p) as f:
            return Response(f.read(), mimetype="text/vtt; charset=utf-8",
                            headers={"Content-Disposition": 'attachment; filename="transcript.vtt"'})
    if kind == "audio.wav":
        p = os.path.join(d, "audio.wav")
        if not os.path.exists(p):
            return jsonify({"error": "audio not ready"}), 404
        with open(p, "rb") as f:
            data = f.read()
        return Response(data, mimetype="audio/wav",
                        headers={"Content-Disposition": 'attachment; filename="meeting-audio.wav"'})
    return jsonify({"error": f"unknown kind {kind}"}), 404


def _render_doc(kind, segs, summary, meta, d, fmt, base_name):
    """Render transcript/summary/combined as Markdown or PDF."""
    # session names are user-editable: keep the download filename header-safe
    base_name = re.sub(r'["\\\x00-\x1f\x7f]', "", base_name) or "meeting"
    if fmt == "pdf":
        if kind == "transcript":
            html_str = report.transcript_html(segs, meta)
        elif kind == "summary":
            if not summary:
                return jsonify({"error": "summary not ready yet"}), 409
            html_str = report.summary_html(summary, meta)
        else:
            html_str = report.combined_html(segs, summary, meta)
        pdf_path = os.path.join(d, f"{kind}.pdf")
        try:
            report.render_pdf(html_str, pdf_path)
        except Exception as e:
            log.exception("PDF render failed (%s)", kind)
            return jsonify({"error": f"pdf render failed: {e}"}), 500
        with open(pdf_path, "rb") as f:
            data = f.read()
        fn = f"{base_name}-{kind}.pdf"
        return Response(data, mimetype="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{fn}"'})

    # markdown (default)
    if kind == "transcript":
        body = report.transcript_markdown(segs, meta)
        fn = f"{base_name}-transcript.md"
    elif kind == "summary":
        if not summary:
            return jsonify({"error": "summary not ready yet"}), 409
        body = summary
        fn = f"{base_name}-summary.md"
    else:
        body = report.combined_markdown(segs, summary, meta)
        fn = f"{base_name}-notes.md"
    return Response(body, mimetype="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{fn}"'})


@app.route("/history/<dir>/download/<kind>")
def history_download(dir, kind):
    """Download artifacts for a PAST session by its directory name.

    kinds: transcript, summary, combined (each with ?format=md|pdf), vtt, audio.wav
    """
    d = os.path.join(OUTPUT_ROOT, os.path.basename(dir))
    if not os.path.isdir(d) or not os.path.exists(os.path.join(d, "meta.json")):
        return jsonify({"error": "session not found"}), 404
    loaded = _load_session_dir(d)
    if not loaded:
        return jsonify({"error": "could not load session"}), 500
    segs, _, m = loaded
    meta = _report_meta(d)
    summary = _read_summary(d)
    fmt = request.args.get("format", "md").lower()
    base_name = (m.get("name") or "meeting").replace("/", "-")

    if kind in ("transcript", "summary", "combined"):
        return _render_doc(kind, segs, summary, meta, d, fmt, base_name=base_name)
    if kind == "vtt":
        p = os.path.join(d, "transcript.vtt")
        if not os.path.exists(p):
            return jsonify({"error": "no vtt"}), 404
        with open(p) as f:
            return Response(f.read(), mimetype="text/vtt; charset=utf-8",
                            headers={"Content-Disposition": 'attachment; filename="transcript.vtt"'})
    if kind == "audio.wav":
        p = os.path.join(d, "audio.wav")
        if not os.path.exists(p):
            return jsonify({"error": "no audio"}), 404
        with open(p, "rb") as f:
            data = f.read()
        return Response(data, mimetype="audio/wav",
                        headers={"Content-Disposition": 'attachment; filename="meeting-audio.wav"'})
    return jsonify({"error": f"unknown kind {kind}"}), 404


@app.route("/history/<dir>/regenerate", methods=["POST"])
def history_regenerate(dir):
    """Re-run the summary for a PAST session with (possibly new) settings."""
    data = request.get_json(silent=True) or {}
    from summarize import TEMPLATES, LENGTHS
    template = data.get("template") if data.get("template") in TEMPLATES else "default"
    length = data.get("length") if data.get("length") in LENGTHS else "medium"
    d = os.path.join(OUTPUT_ROOT, os.path.basename(dir))
    if not os.path.isdir(d) or not os.path.exists(os.path.join(d, "meta.json")):
        return jsonify({"error": "session not found"}), 404
    ok = _regenerate(d, template=template, length=length)
    return (jsonify({"ok": True}), 202 if ok else
            (jsonify({"ok": False, "error": "another regeneration is already running"}), 409))


@app.route("/history/<dir>/rediarize", methods=["POST"])
def history_rediarize(dir):
    """Re-run speaker diarization on a PAST session from its saved audio,
    then regenerate the summary so it sees the new speaker labels."""
    d = os.path.join(OUTPUT_ROOT, os.path.basename(dir))
    if not os.path.isdir(d) or not os.path.exists(os.path.join(d, "meta.json")):
        return jsonify({"error": "session not found"}), 404
    wav = os.path.join(d, "audio.wav")
    if not os.path.exists(wav):
        return jsonify({"error": "no saved audio for this session"}), 404
    if not REGEN_LOCK.acquire(blocking=False):
        return jsonify({"ok": False, "error": "another job is already running"}), 409
    # REGEN_LOCK is held from here on; work() releases it when the job ends,
    # just before handing off to _regenerate (which re-acquires it itself)
    def work():
        try:
            sse_broadcast("status", {"msg": "re-running speaker detection…"})
            audio, _sr = sf.read(wav, dtype="float32")
            if audio.ndim > 1:
                audio = audio.mean(axis=1)
            t0 = time.time()
            spk_segs = diarize(audio, SR, backend=DIAR_BACKEND)
            with open(os.path.join(d, "meta.json")) as f:
                meta = json.load(f)
            segs = [SpeakerSegment(s["start"], s["end"], s["text"])
                    for s in meta.get("segments", [])]
            assign_speakers(spk_segs, segs)
            n_spk = max((s.speaker for s in segs), default=0) + 1
            meta["speakers"] = n_spk
            meta["segments"] = [{"start": s.start, "end": s.end, "text": s.text,
                                 "speaker": s.speaker} for s in segs]
            meta.setdefault("timings", {})["diarization_s"] = round(time.time() - t0, 1)
            _write_json(os.path.join(d, "meta.json"), meta)
            write_outputs(d, meta.get("language", ""), "", None, segs)
            sse_broadcast("status", {"msg": f"speaker detection done: {n_spk} speakers"})
        except Exception as e:
            log.exception("re-diarize failed")
            with session.lock:
                session.status = "error"
            sse_broadcast("status", {"msg": f"speaker detection failed: {e}"})
            return
        finally:
            REGEN_LOCK.release()
        # summary needs the new labels — regenerate it too
        _regenerate(d, template=meta.get("template"), length=meta.get("length"))

    threading.Thread(target=work, daemon=True).start()
    return jsonify({"ok": True}), 202


@app.route("/history/<dir>/view")
def history_view(dir):
    """Return a past session's transcript as JSON for the UI to render."""
    d = os.path.join(OUTPUT_ROOT, os.path.basename(dir))
    loaded = _load_session_dir(d) if os.path.isdir(d) else None
    if not loaded:
        return jsonify({"error": "session not found"}), 404
    segs, _, m = loaded
    # header block of summary.md is stripped for display: the UI already shows
    # timings + models as a notes line, and downloads serve the raw file
    summary = report.strip_summary_header(_read_summary(d))
    return jsonify({
        "name": m.get("name"), "created_at": m.get("created_at"),
        "language": m.get("language"), "duration_s": m.get("duration_s"),
        "speakers": m.get("speakers"),
        "template": m.get("template", "default"),
        "length": m.get("length", "medium"),
        "timings": m.get("timings") or {},
        "models": m.get("models") or {},
        "segments": [{"start": s.start, "end": s.end, "text": s.text,
                      "speaker": s.speaker} for s in segs],
        "summary": summary,
    })


@app.route("/events")
def events():
    import queue
    q = queue.Queue()
    # per-client language filter (?lang=en,ko): caption/join screens subscribe
    # to their own target language and skip the other room languages' events
    langs = {c for c in (request.args.get("lang") or "").split(",") if c}

    def keep(payload):
        return _event_for_langs(payload, langs)

    # Snapshot the replay buffer AND register the client in one critical
    # section, then yield OUTSIDE the lock — yielding while holding sse_lock
    # used to stall every sse_broadcast (and every worker thread broadcasting)
    # for as long as one slow client stopped reading.
    with sse_lock:
        replay = [p for p in session.events if keep(p)]
        sse_clients.append(q)

    def gen(q=q, replay=replay):
        for p in replay:                 # replay history to late joiners
            yield f"event: {p['event']}\ndata: {json.dumps(p['data'])}\n\n"
        while True:
            try:
                ev = q.get(timeout=15)
                if keep(ev):
                    yield f"event: {ev['event']}\ndata: {json.dumps(ev['data'])}\n\n"
            except Exception:
                yield ": keepalive\n\n"

    def gen_guarded(q=q):
        try:
            yield from gen(q)
        finally:
            with sse_lock:
                if q in sse_clients:
                    sse_clients.remove(q)

    return Response(gen_guarded(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- file mode

def run_file(path: str, source_name: str = None, live_step_s: int = 8):
    """Full pipeline on a local audio file (test / no-Mac path).

    live_step_s: how often to emit simulated live lines while processing.
    Small for short demo files; large for long uploads so we don't double the work.
    """
    log.info("file mode: %s", path)
    # uploads land in the temp dir: keep the label, then delete the file as
    # soon as its audio is in memory (even if loading fails)
    is_temp = os.path.abspath(path).startswith(tempfile.gettempdir())
    label = source_name or os.path.basename(path)
    try:
        data, sr = sf.read(path, dtype="float32")
    finally:
        if is_temp:
            try: os.unlink(path)
            except OSError: pass
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sr != SR:
        import scipy.signal as sig
        n_out = int(len(data) * SR / sr)
        data = sig.resample_poly(data, SR, sr).astype(np.float32)[:n_out]

    _reuse_session()
    session.load_audio(data)
    session.status = "live"
    sse_broadcast("status", {"msg": f"{label}: {len(data)/SR:.1f}s of audio loaded"})
    if (LIVE_MODE == "final" or INCREMENTAL) and engine.model is None:
        engine.load_final()
    if INCREMENTAL:
        # real incremental pass: every block is transcribed once, live events
        # come from the same pass, final_pass only waits for the last blocks
        session.worker_done.clear()
        threading.Thread(target=worker_loop, daemon=True).start()
    elif LIVE_MODE is not None:
        # simulate live subtitles for the demo, then final pass
        step = int(live_step_s * SR)
        for i in range(0, len(data), step):
            if session.abort_event.is_set():
                _finish_cancelled()
                return
            chunk = data[max(0, i - LIVE_WINDOW_S * SR):i + SR]
            lang, text = engine.transcribe(chunk, SR)
            sse_broadcast("live", {"text": " ".join(text.split()) or "(listening…)",
                                   "t": round(i / SR, 1)})
            time.sleep(0.2)
    session.status = "finalizing"
    final_pass()
    # wait for the summary thread to finish so `--file` runs to completion
    for _ in range(1200):  # up to ~30 min for a long meeting + slow LLM
        if session.status in ("done", "error", "idle"):   # idle = cancelled
            break
        time.sleep(1.5)
    log.info("file mode finished: status=%s", session.status)


# ---------------------------------------------------------------- main

def _lan_ip() -> str:
    """Best guess at this machine's LAN IP (what clients will dial).

    socket.gethostbyname(gethostname()) raises or returns 127.0.0.1 on macOS,
    so use the connectionless-UDP trick: the kernel picks the source address
    of the route to `addr` without sending any packet."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))   # never sent; just picks the route
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"                 # offline: cert still works locally
    finally:
        s.close()


_LLM_PROC = None       # managed llama-server, when we start one


def _configure_llm_slots(args):
    summary_url = (args.summary_url or os.environ.get("SUMMARY_API_URL")
                   or os.environ.get("LM_STUDIO_URL"))
    llm_url = args.llm_url or os.environ.get("SECONDED_LLM_URL")
    if args.llm_install == "off":
        summary_url = summary_url or ""
        llm_url = llm_url or ""
    _summarize_mod.configure(url=summary_url, model=args.summary_model)
    _translate_mod.configure_llm(url=llm_url, model=args.llm_model)


def _llm_configured(args) -> bool:
    """True when an LLM endpoint was explicitly provided (flag or env,
    including the legacy LM_STUDIO_* aliases) — auto-setup stands down."""
    env = os.environ
    return bool(args.summary_url or args.llm_url or args.llm_launch
                or env.get("SUMMARY_API_URL") or env.get("SECONDED_LLM_URL")
                or env.get("LM_STUDIO_URL") or env.get("LM_STUDIO_MODEL"))


def _bring_up_local_llm(port: int):
    """LLM slot auto-setup (the never-skip path): adopt a discovered local
    OpenAI-compatible server, else install the llama.cpp runtime + this
    tier's GGUF and launch a resident llama-server (llm_setup.py). Runs in
    the background so the UI is reachable during first-run downloads; when
    done it wires the translation slot — and the summary slot, which was
    unconfigured by definition here, so adopting is safe. Only called when
    _llm_configured(args) is false and --llm-launch isn't in use."""
    def _progress(msg):
        log.info("llm setup: %s", msg)
        sse_broadcast("status", {"msg": f"local LLM setup — {msg}"})

    def _run():
        global _LLM_PROC
        tier = (ACTIVE_TIER if ACTIVE_TIER in tiers.TIER_ORDER
                else tiers.auto_tier(tiers.detect_hardware()))
        try:
            res = llm_setup.bring_up(tier, port=port, progress=_progress)
            _LLM_PROC = res.get("proc")
            _translate_mod.configure_llm(url=res["url"], model=res["model"])
            _summarize_mod.LMSTUDIO_URL = res["url"]
            _summarize_mod.MODEL = res["model"]
            _progress(f"ready — {res['label']} (model {res['model']})")
            sse_broadcast("status", {"msg": f"LLM ready — {res['label']}"})
        except Exception as e:                        # noqa: BLE001
            llm_setup.mark_failed(e)
            log.error("LLM slot setup failed: %s — start LM Studio/Ollama, "
                      "point --summary-url at an endpoint, or run "
                      "`seconded doctor`; summaries/translation stay "
                      "unavailable until one answers", e)
            sse_broadcast("status", {"msg": f"LLM setup failed: {e}"})
    threading.Thread(target=_run, daemon=True, name="llm-setup").start()


def _apply_tier(args):
    """Resolve --tier against the bundle registry (issue #1) and apply the
    slots whose backend is already wired; 'off' keeps today's per-flag
    behavior. Pending slots are only announced, never silently swapped."""
    global ACTIVE_TIER, LIVE_BACKEND, LIVE_COMMIT_MODEL
    hw = tiers.detect_hardware()
    suggested = tiers.auto_tier(hw)
    mem = "?" if hw["mem_gb"] is None else hw["mem_gb"]
    if args.tier == "off":
        ACTIVE_TIER = "off"
        log.info("hardware: %s GB RAM, gpu=%s, %s cores — suggested tier '%s' "
                 "(--tier off keeps today's models; see GET /api/tiers)",
                 mem, hw["gpu"], hw["cores"], suggested)
        return
    tid = suggested if args.tier == "auto" else args.tier
    ACTIVE_TIER = tid
    b = tiers.bundle(tid)
    log.info("model tier: %s — %s", b["label"], b["desc"])
    for slot, m in b["slots"].items():
        log.info("  %-9s %s [%s]%s", slot, m["id"], m["license"],
                 "" if m["ready"] else "  (backend pending)")
    fa = b["slots"]["final_asr"]
    if (fa["ready"] and engine.backend_name == fa.get("backend")
            and not args.asr_model and not os.environ.get("ASR_MODEL")):
        engine.model_id = fa["id"]
        log.info("final ASR model from tier: %s", engine.model_id)
    la = b["slots"]["live_asr"]
    commit = la.get("commit")
    if (la["ready"] and commit and not getattr(args, "live_commit_model", None)
            and not os.environ.get("LIVE_COMMIT_MODEL")):
        LIVE_COMMIT_MODEL = commit["id"]
        log.info("live commit ASR model from tier: %s (~%s MB)",
                 commit["id"], commit.get("approx_mb") or "?")
    if LIVE_BACKEND == "off" and la["ready"] and livemod.auto_kind() != "off":
        LIVE_BACKEND = "auto"
        log.info("live ASR enabled by tier: lane %s (override: --live-backend)",
                 livemod.auto_kind())
    elif la["ready"] and LIVE_BACKEND in ("", "auto", "none"):
        log.info("live ASR: %s partials + %s commits (override: "
                 "--live-backend / --live-commit-model)", la["id"],
                 LIVE_COMMIT_MODEL)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", help="run pipeline on a local audio file instead of streaming")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--https-port", type=int, default=None,
                    help="also serve HTTPS on this port (off by default — plain HTTP does "
                         "everything, mic included on localhost; HTTPS is needed for browser "
                         "mic capture from OTHER devices. Cert: mkcert > openssl > built-in "
                         "pure-Python self-signed; HTTPS failure degrades to HTTP-only)")
    ap.add_argument("--no-live", action="store_true",
                    help="skip live subtitles entirely; only run the final pass at end")
    ap.add_argument("--no-incremental", action="store_true",
                    help="disable incremental (during-meeting) transcription; transcribe "
                         "everything after the meeting ends instead (slower overall)")
    ap.add_argument("--diar-backend", choices=["ecapa", "resemblyzer"],
                    default=os.environ.get("DIAR_BACKEND", "ecapa"),
                    help="speaker diarization backend (default: ecapa; env DIAR_BACKEND). "
                         "resemblyzer is lighter but English-centric and weak on other languages.")
    ap.add_argument("--asr-backend", choices=sorted(set(BACKENDS)),
                    default=os.environ.get("ASR_BACKEND", "qwen"),
                    help="ASR backend (default: qwen; env ASR_BACKEND)")
    ap.add_argument("--asr-model", default=os.environ.get("ASR_MODEL"),
                    help="ASR model id (HF repo or local dir; default per backend)")
    ap.add_argument("--asr-aligner", default=os.environ.get("ASR_ALIGNER"),
                    help="qwen backend forced aligner id, or 'none' to disable timestamps")
    ap.add_argument("--asr-device", default=os.environ.get("ASR_DEVICE"),
                    help="ASR execution device: cpu, cuda, mps (default: auto — "
                         "Apple Silicon GPU when available, else cpu; env ASR_DEVICE)")
    ap.add_argument("--summary-url",
                    default=os.environ.get("SUMMARY_API_URL"),
                    help="OpenAI-compatible /v1/chat/completions URL for summaries")
    ap.add_argument("--summary-model",
                    default=os.environ.get("SUMMARY_MODEL"),
                    help="model name the summary backend expects")
    ap.add_argument("--tier", choices=["off", "auto"] + list(tiers.TIER_ORDER),
                    default=os.environ.get("SECONDED_TIER", "off"),
                    help="model bundle tier (see tiers.py / issue #1): auto = pick from "
                         "detected hardware; off = today's per-flag defaults (default). "
                         "Env: SECONDED_TIER.")
    ap.add_argument("--live-backend",
                    choices=["off", "auto", "hybrid", "sherpa", "whisper-live",
                             "fake", "qwen", "faster-whisper"],
                    default=os.environ.get("SECONDED_LIVE_BACKEND", "auto"),
                    help="live ASR lane (issue #2): auto (default) = best "
                         "available — hybrid (sherpa streaming partials + "
                         "committed text from --live-commit-model) when both "
                         "packages are installed, else whisper-live (dedicated "
                         "batch lane, no partials), else sherpa; hybrid forces "
                         "the two-speed lane; sherpa = streaming model commits "
                         "itself; whisper-live = dedicated faster-whisper "
                         "utterance commits; fake = scripted no-model demo; "
                         "qwen/faster-whisper reuse the final ASR engine per "
                         "utterance. off = classic block-based subtitles. "
                         "Env: SECONDED_LIVE_BACKEND.")
    ap.add_argument("--live-model", default=os.environ.get("LIVE_ASR_MODEL"),
                    help="live streaming (partial) model: local sherpa model "
                         "dir or HF repo id (default: streaming zipformer "
                         "bilingual zh-en; env LIVE_ASR_MODEL)")
    ap.add_argument("--live-commit-model",
                    default=os.environ.get("LIVE_COMMIT_MODEL"),
                    help="faster-whisper model for the committed live text "
                         "(the text translation/dubbing build on): HF repo id "
                         "or local CT2 dir — bigger = more accurate but "
                         "slower (default: Systran/faster-whisper-small; tiers "
                         "swap the size; env LIVE_COMMIT_MODEL)")
    ap.add_argument("--tts-backend",
                    choices=["off", "auto", "sherpa", "http", "fake"],
                    default=os.environ.get("SECONDED_TTS_BACKEND", "auto"),
                    help="server-side TTS for translated speech (issue #3): "
                         "auto (default) = sherpa-onnx with the zh+en Kokoro "
                         "int8 model (one-time download on first use; clients "
                         "still opt into voice playback explicitly), sherpa = "
                         "local sherpa TTS model dir, http = any OpenAI-"
                         "compatible /v1/audio/speech endpoint, fake = test/"
                         "demo tones. off disables server dubbing (browser "
                         "speechSynthesis still works). Env: SECONDED_TTS_BACKEND.")
    ap.add_argument("--tts-model", default=os.environ.get("SECONDED_TTS_MODEL"),
                    help="sherpa TTS model dir (env SECONDED_TTS_MODEL)")
    ap.add_argument("--tts-url", default=os.environ.get("SECONDED_TTS_URL"),
                    help="OpenAI-compatible /v1/audio/speech URL for the http "
                         "TTS backend (env SECONDED_TTS_URL)")
    ap.add_argument("--llm-url", default=os.environ.get("SECONDED_LLM_URL"),
                    help="translation/LLM slot endpoint (OpenAI-compatible); "
                         "defaults to the summary backend (env SECONDED_LLM_URL)")
    ap.add_argument("--llm-model", default=os.environ.get("SECONDED_LLM_MODEL"),
                    help="model name for the translation/LLM slot (env SECONDED_LLM_MODEL)")
    ap.add_argument("--llm-launch", default=os.environ.get("LLM_MODEL_PATH"),
                    help="GGUF path: start a resident llama-server for the "
                         "translation slot and point it there (requires the "
                         "llama-server binary; env LLM_MODEL_PATH)")
    ap.add_argument("--llm-port", type=int,
                    default=int(os.environ.get("LLM_PORT", "8081")),
                    help="port for --llm-launch and for the auto-installed "
                         "llama-server (env LLM_PORT, default 8081)")
    ap.add_argument("--llm-install", choices=["auto", "off"],
                    default=os.environ.get("SECONDED_LLM_INSTALL", "auto"),
                    help="LLM slot auto-setup: auto (default) = if no LLM "
                         "endpoint is configured and none is found on the "
                         "local ports, install the llama.cpp runtime + this "
                         "tier's GGUF (first-run download) and run a resident "
                         "llama-server; off = never install — summaries and "
                         "translation then require your own endpoint. "
                         "Env: SECONDED_LLM_INSTALL.")
    ap.add_argument("--auth-token",
                    default=os.environ.get("SECONDED_TOKEN") or None,
                    help="require this access token for every request (env SECONDED_TOKEN). "
                         "Unset = no authentication (default; fine on a trusted LAN).")
    args = ap.parse_args()

    DIAR_BACKEND = args.diar_backend  # noqa: PLW0603 — module-level main block
    LIVE_BACKEND = args.live_backend  # noqa: PLW0603
    LIVE_ASR_MODEL = args.live_model  # noqa: PLW0603
    LIVE_COMMIT_MODEL = (args.live_commit_model
                         or livemod.DEFAULT_COMMIT_MODEL)  # noqa: PLW0603
    TTS_BACKEND = args.tts_backend    # noqa: PLW0603
    TTS_MODEL = args.tts_model        # noqa: PLW0603
    TTS_URL = args.tts_url            # noqa: PLW0603
    _configure_llm_slots(args)
    if args.llm_launch:
        # bring the resident GGUF server up in the background so the UI is
        # reachable while llama.cpp loads the weights
        def _bring_up_llm():
            try:
                binary = shutil.which("llama-server")
                if not binary:      # GGUF supplied but no runtime: install one
                    binary = llm_setup.install_runtime(
                        progress=lambda m: log.info("llama.cpp runtime: %s", m))
                _proc, url = _translator_mod.launch_llama_server(
                    args.llm_launch, port=args.llm_port, binary=binary)
                _translate_mod.configure_llm(url=url, model="seconded-llm")
                log.info("translation slot: resident llama-server at %s", url)
            except Exception as e:
                log.error("resident llama-server (--llm-launch) failed: %s", e)
        threading.Thread(target=_bring_up_llm, daemon=True).start()

    # SIGTERM (seconded stop, kill) must still run the atexit hooks that
    # terminate our resident llama-server child — plain SIGTERM would orphan it
    def _term(signum, frame):
        raise SystemExit(0)
    for _sig in ("SIGTERM", "SIGHUP") if hasattr(signal, "SIGHUP") else ("SIGTERM",):
        try:
            signal.signal(getattr(signal, _sig), _term)
        except (ValueError, AttributeError, OSError):
            pass    # non-main thread / platform without SIGHUP

    if args.auth_token:
        AUTH_TOKEN = args.auth_token  # noqa: PLW0603 — module-level main block
        log.info("AUTH ENABLED — all requests need the access token "
                 "(login page at /, cookie persists 30 days)")
    else:
        log.info("auth disabled — anyone who can reach these ports has full access "
                 "(set --auth-token / SECONDED_TOKEN if others can reach this network)")

    if args.no_live:
        LIVE_MODE = None
        INCREMENTAL = False   # --no-live means: no CPU work during the meeting
    if args.no_incremental:
        INCREMENTAL = False

    engine.configure(backend=args.asr_backend, model=args.asr_model,
                     aligner=args.asr_aligner, device=args.asr_device)
    _apply_tier(args)
    LLM_INSTALL = args.llm_install              # noqa: PLW0603
    if (LLM_INSTALL != "off" and not _llm_configured(args)
            and not args.llm_launch):
        log.info("llm slot: nothing configured — bringing one up in the "
                 "background (adopt any local server, else install "
                 "llama.cpp + the %s model; --llm-install off disables)",
                 ACTIVE_TIER if ACTIVE_TIER in tiers.TIER_ORDER else
                 "hardware-suggested tier's")
        _bring_up_local_llm(args.llm_port)
    elif (LLM_INSTALL == "off" and not args.llm_launch
          and not _translate_mod.is_available()):
        llm_setup.mark_off()
        log.warning("llm slot: auto-install disabled (--llm-install off) and "
                    "no endpoint configured — summaries/translation refuse "
                    "until SUMMARY_API_URL / --summary-url points somewhere")
    log.info("ASR: %s", engine.description)
    _lane = _live_kind()
    log.info("Live ASR lane: %s%s", _lane,
             f" (committed text: {LIVE_COMMIT_MODEL})"
             if _lane in ("hybrid", "whisper-live") else
             "" if _lane != "off" else " (off — classic block subtitles)")
    log.info("Summary: %s", f"{_summarize_mod.MODEL} @ {_summarize_mod.LMSTUDIO_URL}"
             if _summarize_mod.LMSTUDIO_URL else "unavailable")
    log.info("Translation slot: %s", " @ ".join(
        reversed(_translate_mod.chat_endpoint()))
        if _translate_mod.is_available() else "unavailable")
    if TTS_BACKEND not in ("", "off", "none"):
        # warm the dubbing voice in the background: the auto model may need
        # a one-time download, and server startup must not wait for it
        threading.Thread(target=_ensure_tts, daemon=True,
                         name="tts-warmup").start()

    if args.file:
        # run_file loads whichever models LIVE_MODE needs; UI watches progress via SSE
        threading.Thread(target=lambda: (run_file(args.file)), daemon=True).start()

    # HTTPS is strictly opt-in (--https-port) and may never be fatal: every
    # machine can run HTTP-only, where uploads, downloads and even the mic
    # work — browsers treat http://localhost as a secure context.
    ssl_ctx = _https_cert() if args.https_port else None
    if args.https_port and ssl_ctx is None:
        log.warning("HTTPS requested but no certificate could be created — "
                    "continuing HTTP-only. Mic capture on this computer still "
                    "works at http://localhost:%d; for the mic on other devices "
                    "install mkcert (`winget install mkcert` on Windows / "
                    "`brew install mkcert` on macOS) and restart.", args.port)
    elif ssl_ctx:
        log.info("HTTPS on port %d — other devices on this network open "
                 "https://%s:%d/ (mic capture needs HTTPS); install the local CA "
                 "via http://localhost:%d/rootca to skip warnings",
                 args.https_port, _lan_ip() or "<this-ip>", args.https_port, args.port)

    if ssl_ctx:
        # serve BOTH plain HTTP and HTTPS concurrently — HTTP comes up FIRST:
        # an HTTPS problem must never cost the user their HTTP server
        from werkzeug.serving import make_server
        http_srv = make_server("0.0.0.0", args.port, app, threaded=True)
        threading.Thread(target=http_srv.serve_forever, daemon=True).start()
        log.info("HTTP on port %d (uploads/downloads work here too)", args.port)
        try:
            https_srv = make_server("0.0.0.0", args.https_port, app, threaded=True,
                                    ssl_context=ssl_ctx)
        except OSError as e:
            log.warning("could not bind HTTPS port %d (%s) — continuing HTTP-only",
                        args.https_port, e)
            http_srv.serve_forever()
        else:
            https_srv.serve_forever()
    else:
        app.run(host="0.0.0.0", port=args.port, threaded=True)
