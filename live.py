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

"""Live streaming pipeline — issue #2 (phase 2 of the tier design).

Audio fed to ``LivePipeline.feed()`` is segmented by an event-driven energy
VAD, transcribed by a streaming ASR backend ~0.5 s after the speaker stops
talking, and labeled with an online speaker tracker (per-utterance embedding
-> nearest running centroid). Committed utterances and rolling partials reach
the UI over SSE; the meeting's utterance log is written to utterances.jsonl.

Backend registry (`create_backend`):
  hybrid   (default auto lane when both packages are installed) two-speed:
           sherpa streaming zipformer paints the fast partials, while a
           stronger multilingual batch model (faster-whisper slot) re-listens
           to every finished utterance and produces the COMMITTED text that
           the transcript, the live translation and the dubbing build on.
           Committed quality is what actually matters — partials only scroll.
  sherpa   sherpa-onnx streaming zipformer (tier live_asr partial slot;
           ~100–200 MB int8 ONNX, RTF ~0.05 on CPU) — real streaming
           partials; commits from the same streaming model (zh+en focused).
  whisper  dedicated faster-whisper lane (no partials): per-utterance commits
           with the live commit model when sherpa-onnx is missing; used by
           `auto` so every install gets utterance-grade live text.
  fake     deterministic scripted backend for tests and UI demos; no models.
  qwen / faster-whisper
           reuse the server's shared final ASR engine per utterance (no
           partials; shares the final pass's model load and its lock).

Select with env vars (or CLI flags on server.py):
  SECONDED_LIVE_BACKEND   off | auto (default) | hybrid | sherpa | whisper |
                          fake | qwen | faster-whisper
  LIVE_ASR_MODEL          sherpa streaming model dir or HF repo id
  LIVE_COMMIT_MODEL       faster-whisper model for committed live text
                          (default below; tiers swap the size)
  LIVE_ASR_LANGUAGE       hard-pin the live ASR language (default: adaptive —
                          confident per-utterance detection with a stable
                          fallback for short/weak clips)
"""
import importlib.util
import logging
import os
import queue
import re
import threading
import time

import numpy as np

log = logging.getLogger("live")

SR = 16000

#: default streaming model for the live slot's partial lane (issue #1 audit:
#: Apache-2.0; still the best small zh+en streaming transducer in the sherpa
#: zoo — the committed text no longer depends on it, see LIVE_COMMIT_MODEL)
DEFAULT_SHERPA_MODEL = ("csukuangfj/"
                        "sherpa-onnx-streaming-zipformer-bilingual-"
                        "zh-en-2023-02-20")

#: default batch model for the live slot's COMMIT lane: multilingual (fixes
#: non-zh/en meetings turning to noise), ~0.5–2 s per utterance on CPU
#: (measured 2026-12-03), MIT-licensed CT2 conversion of Whisper; tiers swap
#: the size (base / small / large-v3-turbo), same lane shape everywhere.
DEFAULT_COMMIT_MODEL = "Systran/faster-whisper-small"

#: faster-whisper aliases of the live batch lane
WHISPER_KINDS = ("faster-whisper", "faster_whisper", "whisper")

_CJK = r"\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af"


def clean_text(t: str) -> str:
    """Collapse whitespace; sherpa emits ' ' between CJK glyphs — undo that."""
    t = re.sub(r"[ \t\u3000]+", " ", (t or "").strip())
    t = re.sub(rf"(?<=[{_CJK}]) (?=[{_CJK}])", "", t)
    return t


# ------------------------------------------------------------------ segmenter

class SpeechSegmenter:
    """Online energy-VAD utterance segmenter (16 kHz mono float32 in).

    feed() returns the utterances completed by that chunk as dicts:
      {"start": s, "end": s, "audio": np.float32 array, "wall_end": monotonic}

    Boundaries: speech starts above max(abs_floor, noise * start_mult) with
    ~0.15 s pre-roll; it ends after end_silence_s of silence. Blips shorter
    than min_speech_s are dropped as noise; speech longer than max_utterance_s
    is force-committed so the transcript keeps flowing.
    """

    def __init__(self, sr: int = SR, end_silence_s: float = 0.5,
                 min_speech_s: float = 0.25, max_utterance_s: float = 12.0,
                 pre_roll_s: float = 0.15, abs_floor: float = 0.006,
                 start_mult: float = 4.0, release_mult: float = 2.5,
                 win_s: float = 0.02):
        if sr <= 0 or end_silence_s <= 0 or win_s <= 0:
            raise ValueError("invalid segmenter parameters")
        self.sr = sr
        self.win = max(1, int(win_s * sr))
        self.end_silence = max(1, int(end_silence_s / win_s))
        self.min_samples = int(min_speech_s * sr)
        self.max_samples = int(max_utterance_s * sr)
        self.pre_roll = max(0, int(pre_roll_s / win_s))
        self.abs_floor = abs_floor
        self.start_mult = start_mult
        self.release_mult = release_mult
        self.noise = 1e-4          # running noise-floor RMS estimate
        self._pending = []         # leftover sub-window samples
        self._ring = []            # pre-roll frames (window-sized arrays)
        self._cur = []             # current utterance frames
        self._cur_samples = 0
        self._preroll_at_start = 0  # samples of pre-roll at utterance head
        self._silence = 0
        self._in_speech = False
        self._pos = 0              # samples consumed so far
        self.stats = {"emitted": 0, "dropped_blips": 0, "forced": 0}

    def _frame_voiced(self, rms: float) -> "bool | None":
        """True/False from the hysteresis gate, None while undecidable."""
        if rms > max(self.abs_floor, self.noise * self.start_mult):
            return True
        if rms < self.abs_floor * 0.5:
            return False          # definite quiet — learn the noise floor
        if rms > self.noise * self.release_mult:
            return True
        return None

    def feed(self, pcm: np.ndarray):
        if pcm.dtype != np.float32:
            pcm = pcm.astype(np.float32)
        out = []
        buf = np.concatenate([self._pending, pcm]) if len(self._pending) else pcm
        n = len(buf) // self.win
        self._pending = buf[n * self.win:].copy()
        for i in range(n):
            frame = buf[i * self.win:(i + 1) * self.win]
            rms = float(np.sqrt(np.mean(frame * frame)))
            voiced = self._frame_voiced(rms)
            if voiced is None:
                self.noise = 0.95 * self.noise + 0.05 * rms
            if not self._in_speech:
                self._ring.append(frame)
                if len(self._ring) > self.pre_roll + 1:
                    self._ring.pop(0)
                if voiced:
                    self._in_speech = True
                    # pre-roll excludes the current frame (added below once)
                    self._cur = list(self._ring[:-1])
                    self._cur_samples = len(self._cur) * self.win
                    self._preroll_at_start = self._cur_samples
                    self._start = self._pos - self._cur_samples
                    self._silence = 0
            else:
                self._cur.append(frame)
                self._cur_samples += self.win
                if voiced:
                    self._silence = 0
                    if self._cur_samples >= self.max_samples:
                        # monologue: keep the transcript flowing every 12 s
                        self.stats["forced"] += 1
                        self._close(out)
                else:
                    self._silence += 1
                    if self._silence >= self.end_silence:
                        self._close(out)
            self._pos += self.win
        return out

    def _close(self, out: list):
        audio = np.concatenate(self._cur) if self._cur else None
        start = self._start / self.sr
        tail = self._silence * self.win
        self._cur, self._cur_samples, self._silence = [], 0, 0
        self._in_speech = False
        self._ring.clear()
        if audio is None:
            self.stats["dropped_blips"] += 1
            return
        # drop the trailing silence from the ASR input (keep >= 0.25 s)
        if tail > 0 and len(audio) - tail >= int(0.25 * self.sr):
            audio = audio[:-tail]
        # min-speech gate counts the speech only — never the pre-roll head
        if len(audio) - self._preroll_at_start < self.min_samples:
            self.stats["dropped_blips"] += 1
            return
        end = (self._start + len(audio)) / self.sr
        self.stats["emitted"] += 1
        out.append({"start": round(start, 3), "end": round(end, 3),
                    "audio": audio, "wall_end": time.monotonic()})

    def flush(self):
        """Commit whatever speech is open (end of meeting)."""
        out = []
        if self._in_speech and self._cur:
            self._close(out)
        return out


# ------------------------------------------------------------------ backends

class LiveBackend:
    """Interface: feed() streams continuous audio; partial() returns the text
    of the utterance in progress; flush() finalizes it and resets state.
    `segment` is the segmented audio of the utterance about to be committed
    (used by non-streaming backends; sherpa already streamed through it)."""

    name = "live"
    supports_partials = False

    def load(self):
        pass

    def accept(self, pcm: np.ndarray):
        pass

    def partial(self) -> str:
        return ""

    def flush(self, segment: np.ndarray) -> str:
        raise NotImplementedError

    def close(self):
        pass

    @property
    def description(self) -> str:
        return self.name


class ScriptedLiveBackend(LiveBackend):
    """Deterministic backend for tests and UI demos: each committed utterance
    gets the next scripted line (cycling); partials grow word by word."""

    name = "fake"
    supports_partials = True

    def __init__(self, lines=("hello there", "second line", "third one")):
        self.lines = list(lines) or [""]    # empty list would ZeroDivision on %
        self._i = 0
        self._samples = 0
        self._partial_words = 0
        self._lock = threading.Lock()

    def accept(self, pcm: np.ndarray):
        with self._lock:
            self._samples += len(pcm)
            words = self.lines[self._i % len(self.lines)].split()
            # grow one word per 0.5 s of speech received
            self._partial_words = min(len(words), self._samples // 8000)

    def partial(self) -> str:
        with self._lock:
            words = self.lines[self._i % len(self.lines)].split()
            return " ".join(words[:self._partial_words])

    def flush(self, segment: np.ndarray) -> str:
        with self._lock:
            line = self.lines[self._i % len(self.lines)]
            self._i += 1
            self._samples = 0
            self._partial_words = 0
            return line


def sherpa_available() -> bool:
    return importlib.util.find_spec("sherpa_onnx") is not None


def whisper_available() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


def auto_kind() -> str:
    """Best live lane this machine can run right now.

    hybrid (streaming partials + strong committed text) when both packages
    are present; a dedicated whisper batch lane (committed-grade text, no
    partials) when only faster-whisper is; sherpa streaming alone when only
    sherpa-onnx is; else "off" = the classic ~45 s block lane. Every tier
    gets the same lane — tiers differ in commit-model size, not features."""
    if sherpa_available():
        return "hybrid" if whisper_available() else "sherpa"
    if whisper_available():
        return "whisper-live"
    return "off"


class SherpaLiveBackend(LiveBackend):
    """sherpa-onnx streaming zipformer (transducer). `model` is a local model
    directory or a Hugging Face repo id (downloaded once to ~/.cache/seconded
    via huggingface_hub, int8 files preferred)."""

    name = "sherpa"
    supports_partials = True

    def __init__(self, model: str = None, num_threads: int = 0):
        self.model_ref = (model or os.environ.get("LIVE_ASR_MODEL")
                          or DEFAULT_SHERPA_MODEL)
        self.num_threads = num_threads or max(1, min(4, (os.cpu_count() or 4) // 2))
        self.recognizer = None
        self._stream = None
        self._buf = np.zeros(0, np.float32)
        self._chunk = int(0.1 * SR)

    # -- model files ------------------------------------------------------
    def _model_dir(self) -> str:
        if os.path.isdir(self.model_ref):
            return self.model_ref
        dest = os.path.join(os.path.expanduser("~/.cache/seconded/models"),
                            self.model_ref.split("/")[-1])
        if not os.path.isfile(os.path.join(dest, "tokens.txt")):
            os.makedirs(dest, exist_ok=True)
            try:
                from huggingface_hub import snapshot_download
                log.info("downloading live ASR %s ...", self.model_ref)
                for patterns in (["tokens.txt", "*int8*.onnx"], ["tokens.txt", "*.onnx"]):
                    snapshot_download(self.model_ref, allow_patterns=patterns,
                                      local_dir=dest, local_dir_use_symlinks=False)
                    if any(f.endswith(".onnx") for f in os.listdir(dest)):
                        break
            except Exception as e:
                raise RuntimeError(
                    f"live ASR model {self.model_ref!r} not available locally "
                    f"and download failed: {e}. Pre-download it or point "
                    "LIVE_ASR_MODEL / --live-model at a local sherpa model dir."
                ) from e
        return dest

    def load(self):
        import glob
        import sherpa_onnx
        d = self._model_dir()
        def pick(pat):
            files = sorted(glob.glob(os.path.join(d, pat)))
            ints = [f for f in files if "int8" in f]
            return (ints or files)[0] if (ints or files) else None
        tokens = os.path.join(d, "tokens.txt")
        enc, dec, jn = (pick("encoder*.onnx"), pick("decoder*.onnx"),
                        pick("joiner*.onnx"))
        if not (os.path.exists(tokens) and enc and dec and jn):
            raise RuntimeError(
                f"{d!r} is not a sherpa-onnx streaming transducer model "
                "(need tokens.txt + encoder/decoder/joiner *.onnx)")
        t0 = time.time()
        self.recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=tokens, encoder=enc, decoder=dec, joiner=jn,
            num_threads=self.num_threads, model_type="zipformer",
            sample_rate=SR, feature_dim=80,
            rule2_min_trailing_silence=1.0,   # we segment ourselves (0.5 s)
            rule3_min_utterance_length=300)
        self._stream = self.recognizer.create_stream()
        log.info("live ASR ready in %.1fs (%s, %d threads)",
                 time.time() - t0, os.path.basename(d), self.num_threads)

    def _decode(self, pcm: np.ndarray):
        self._buf = np.concatenate([self._buf, pcm]) if len(self._buf) else pcm
        while len(self._buf) >= self._chunk:
            chunk, self._buf = self._buf[:self._chunk], self._buf[self._chunk:]
            # sherpa-onnx python API: the stream takes the audio, the
            # recognizer drives the decoding loop
            self._stream.accept_waveform(SR, chunk)
            while self.recognizer.is_ready(self._stream):
                self.recognizer.decode_stream(self._stream)

    def accept(self, pcm: np.ndarray):
        if self.recognizer is None:
            raise RuntimeError("live ASR not loaded")
        self._decode(np.ascontiguousarray(pcm, dtype=np.float32))

    def partial(self) -> str:
        if self.recognizer is None:
            return ""
        try:
            res = self.recognizer.get_result(self._stream)
            # sherpa-onnx returns the bare text in some versions, a result
            # object with .text in others
            text = res if isinstance(res, str) else getattr(res, "text", "")
            return clean_text(text or "")
        except Exception:
            return ""

    def flush(self, segment: np.ndarray) -> str:
        # decode the sub-chunk tail still buffered — the last phonemes of the
        # utterance lived here and used to be thrown away with _buf
        if self.recognizer is not None:
            rest, self._buf = self._buf, np.zeros(0, np.float32)
            try:
                if len(rest):
                    # pad with one full chunk of silence so the while-loop in
                    # _decode() drains every last sample instead of re-tailing
                    rest = np.concatenate([rest,
                                           np.zeros(self._chunk, np.float32)])
                    self._decode(rest)
            except Exception:
                log.debug("sherpa flush decode failed", exc_info=True)
        text = self.partial()
        if self.recognizer is not None:
            try:
                self.recognizer.reset(self._stream)
            except Exception:
                pass
        self._buf = np.zeros(0, np.float32)
        return text

    @property
    def description(self) -> str:
        return f"{self.model_ref} via sherpa-onnx (streaming)"


class BatchLiveBackend(LiveBackend):
    """Non-streaming lane: commits each segmented utterance with a full
    transcribe call. No partials. Two roles:

    * dedicated live lane (`engine=None`, the hybrid commit lane / the
      `whisper-live` kind): loads its own small live_mode ASREngine — its own
      model + lock, so it never queues behind the final pass's pre-transcription;
    * shared-engine fallback (`engine=` the server's ASREngine): reuses the
      final model (one load) when the user explicitly asks for
      `qwen`/`faster-whisper` live.

    Whisper lanes run language detection freely on every clip long enough
    to detect reliably (so code-switching meetings keep following the
    speaker), and re-use the last confident detection as a language hint for
    the short clips that would otherwise mis-detect — a wrong language means
    wrong-script garbage straight into the translation lane. `LIVE_ASR_LANGUAGE`
    (or `language=`) hard-pins and disables detection."""

    name = "batch"
    supports_partials = False

    def __init__(self, backend: str = "qwen", model: str = None, engine=None,
                 language: str = None, detect_min_s: float = 2.5):
        self.backend_name = backend
        self.model = model
        self._engine = engine
        language = (language or os.environ.get("LIVE_ASR_LANGUAGE")
                    or "").strip().lower() or None
        if language in ("auto", "none"):
            language = None
        self._lang = language                    # last confident detection
        self.hard_pin = language is not None
        self.detect_min_s = detect_min_s

    def load(self):
        if self._engine is None:
            from asr_engine import ASREngine
            self._engine = ASREngine(backend=self.backend_name,
                                     model=self.model, aligner="none",
                                     live_mode=True)
        if not self._engine.loaded:
            self._engine.load_final()

    def flush(self, segment: np.ndarray) -> str:
        dur = len(segment) / SR if segment is not None else 0.0
        whisper = self.backend_name in WHISPER_KINDS
        if self.hard_pin:
            hint = self._lang
        elif whisper and dur < self.detect_min_s:
            hint = self._lang    # steady short clips; long ones self-detect
        else:
            hint = None
        _lang, text = self._engine.transcribe(segment, SR, language=hint)
        if whisper and not self.hard_pin and hint is None:
            det, prob = self._engine.last_detection()
            if det and prob >= 0.6 and det != self._lang:
                log.info("live ASR language: %s -> %s (p=%.2f)",
                         self._lang or "?", det, prob)
                self._lang = det
        return clean_text(text)

    @property
    def language(self):
        """The live lane's current language (last confident whisper
        detection, or the hard pin); None while unknown / non-whisper lanes."""
        return self._lang

    @property
    def description(self) -> str:
        eng = self._engine
        return (eng.description if eng is not None
                else f"{self.model or self.backend_name} via {self.backend_name}")


class HybridLiveBackend(LiveBackend):
    """Two-speed live lane (the default with everything installed): the
    streaming model paints word-by-word partials while people talk; the
    moment the segmenter closes an utterance, a stronger batch model
    re-listens to that utterance and its text is what gets committed —
    into the utterance log, the live translation and the dubbing.

    Blips below `min_commit_s` keep the streaming text: batch decoders
    hallucinate on <0.5 s clips (measured: small answers noise with "you").
    A failing commit lane degrades to the streaming text, never to silence."""

    name = "hybrid"
    supports_partials = True

    def __init__(self, streaming: LiveBackend, commit: LiveBackend,
                 min_commit_s: float = 0.7, stream_langs=("zh", "en")):
        self.streaming = streaming
        self.commit = commit
        self.min_samples = int(min_commit_s * SR)
        # what the (bilingual zh+en) streaming partial lane can render at all
        self.stream_langs = tuple(stream_langs)
        self.stats = {"commit_fallbacks": 0, "commit_upgrades": 0}

    def load(self):
        self.streaming.load()
        t0 = time.time()
        self.commit.load()
        log.info("live commit lane ready in %.1fs (%s)",
                 time.time() - t0, self.commit.description)

    def accept(self, pcm: np.ndarray):
        self.streaming.accept(pcm)

    def partial(self) -> str:
        lang = getattr(self.commit, "language", None)
        if lang and self.stream_langs and lang not in self.stream_langs:
            # a Spanish meeting through a zh+en streamer is scrolling noise,
            # not subtitles: the committed (whisper) line arrives in ~1 s
            # and carries the real text
            return ""
        return self.streaming.partial()

    def flush(self, segment: np.ndarray) -> str:
        streamed = self.streaming.flush(segment)
        if segment is None or len(segment) < self.min_samples:
            return streamed
        try:
            strong = self.commit.flush(segment)
        except Exception:
            self.stats["commit_fallbacks"] += 1
            log.warning("live commit lane failed; keeping streaming text",
                        exc_info=True)
            return streamed
        if strong:
            self.stats["commit_upgrades"] += 1
            return strong
        return streamed

    def close(self):
        for b in (self.streaming, self.commit):
            try:
                b.close()
            except Exception:
                log.debug("backend close failed", exc_info=True)

    @property
    def language(self):
        return getattr(self.commit, "language", None)

    @property
    def description(self) -> str:
        return (f"partials: {self.streaming.description}"
                f" · commits: {self.commit.description}")


def available(kind: str) -> bool:
    """Can this backend plausibly run here (importable / engine present)?"""
    kind = (kind or "").lower()
    if kind in ("", "off", "none"):
        return False
    if kind == "fake":
        return True
    if kind == "sherpa":
        return sherpa_available()
    if kind == "whisper-live":
        return whisper_available()
    if kind == "hybrid":
        return sherpa_available() and whisper_available()
    return kind in ("qwen",) + WHISPER_KINDS


def create_backend(kind: str, model: str = None, engine=None,
                   commit_model: str = None) -> "LiveBackend | None":
    kind = (kind or "").lower()
    if kind in ("", "off", "none"):
        return None
    if kind == "fake":
        return ScriptedLiveBackend()
    if kind == "sherpa":
        return SherpaLiveBackend(model=model)
    if kind == "hybrid":
        return HybridLiveBackend(
            SherpaLiveBackend(model=model),
            BatchLiveBackend("faster-whisper",
                             commit_model or DEFAULT_COMMIT_MODEL))
    if kind == "whisper-live":
        return BatchLiveBackend("faster-whisper",
                                commit_model or DEFAULT_COMMIT_MODEL)
    if available(kind):
        return BatchLiveBackend(backend=kind, model=model, engine=engine)
    raise ValueError(f"unknown live ASR backend {kind!r} "
                     "(off | auto | hybrid | sherpa | whisper-live | fake | "
                     "qwen | faster-whisper)")


# ------------------------------------------------------------------ speakers

class OnlineSpeakerTracker:
    """Per-utterance speaker labels without waiting for the meeting to end:
    embed the utterance, take the nearest running centroid above `threshold`,
    else open a new speaker (up to max_speakers). Centroids move with an EMA,
    so a speaker's profile improves as the meeting goes on.

    `embedder(audio, sr) -> 1-D vector` comes from diarize.load_embedder()
    (ECAPA / resemblyzer) or any test double."""

    def __init__(self, embedder, threshold: float = None,
                 max_speakers: int = 10, ema: float = 0.3,
                 min_speech_s: float = 0.35):
        self.embedder = embedder
        self.threshold = float(threshold if threshold is not None else
                               os.environ.get("SECONDED_SPK_THRESHOLD", "0.45"))
        self.max_speakers = max_speakers
        self.ema = ema
        self.min_len = int(min_speech_s * SR)
        self.centroids = []          # normalized vectors, index == speaker id
        self.history = []            # [(start_hint unused, end, speaker)]
        self.assignments = 0
        self.last_embedding = None   # normalized vector of the last assign()

    def assign(self, audio: np.ndarray, sr: int = SR) -> int:
        """Returns the speaker id, or -1 when the utterance is too short or
        embedding failed (caller keeps the previous label)."""
        if audio is None or len(audio) < self.min_len:
            return -1
        try:
            vec = np.asarray(self.embedder(np.asarray(audio, np.float32), sr),
                             dtype=np.float32).ravel()
        except Exception:
            log.exception("speaker embedding failed")
            return -1
        n = np.linalg.norm(vec)
        if n <= 0 or not np.all(np.isfinite(vec)):
            return -1
        vec = vec / n
        self.last_embedding = vec          # voice-profile matching (issue #4)
        if not self.centroids:
            self.centroids.append(vec)
            self.assignments += 1
            return 0
        sims = np.stack([float(c @ vec) for c in self.centroids])
        best = int(sims.argmax())
        if sims[best] >= self.threshold:
            c = (1 - self.ema) * self.centroids[best] + self.ema * vec
            self.centroids[best] = c / (np.linalg.norm(c) + 1e-9)
            self.assignments += 1
            return best
        if len(self.centroids) < self.max_speakers:
            self.centroids.append(vec)
            self.assignments += 1
            return len(self.centroids) - 1
        return best                   # over capacity: nearest, no new profile

    @property
    def speaker_count(self) -> int:
        return len(self.centroids)


# ------------------------------------------------------------------ pipeline

class LivePipeline:
    """Glues segmenter + streaming backend + speaker tracker onto the /ingest
    lane. feed() runs on the request thread and never blocks: work goes
    through a bounded queue to a worker thread that emits callbacks
    (on_partial(text), on_utterance(dict), on_status(str))."""

    def __init__(self, backend: LiveBackend, tracker: OnlineSpeakerTracker = None,
                 on_partial=None, on_utterance=None, on_status=None,
                 sr: int = SR, partial_every: float = 0.3,
                 max_failures: int = 5, queue_max: int = 400,
                 segmenter: SpeechSegmenter = None):
        self.sr = sr
        self.backend = backend
        self.tracker = tracker
        self.on_partial, self.on_utterance, self.on_status = on_partial, on_utterance, on_status
        self.partial_every = partial_every
        self.max_failures = max_failures
        self.segmenter = segmenter or SpeechSegmenter(sr=sr)
        self._q: queue.Queue = queue.Queue(maxsize=queue_max)
        self._flock = threading.Lock()      # segmenter access (feed vs flush)
        self._ustop = threading.Lock()      # utterances list
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="live-pipeline")
        self._thread.start()
        self.utterances = []
        self._lat = []
        self._last_partial_at = 0.0
        self._last_partial_text = ""
        self.stats = {"utterances": 0, "partials": 0, "dropped": 0,
                      "failures": 0, "last_latency": None, "avg_latency": None}

    # -- producer side (request thread) -----------------------------------
    def feed(self, pcm: np.ndarray):
        if self._stopped.is_set() or pcm is None or not len(pcm):
            return
        try:
            with self._flock:
                done = self.segmenter.feed(pcm)
        except Exception:
            log.exception("segmenter failed")
            return
        self._put(("audio", np.asarray(pcm, np.float32)))
        for seg in done:
            self._put(("commit", seg))

    def _put(self, item):
        if self._stopped.is_set() and item[0] != "flush":
            return
        try:
            self._q.put_nowait(item)
        except queue.Full:
            self.stats["dropped"] += 1

    # -- consumer side (worker thread) -------------------------------------
    def _run(self):
        while True:
            try:
                kind, payload = self._q.get(timeout=0.25)
            except queue.Empty:
                if self._stopped.is_set():
                    break
                continue
            if kind == "sentinel":
                break
            try:
                self._handle(kind, payload)
            except Exception as e:
                self.stats["failures"] += 1
                log.exception("live pipeline failure")
                if self.on_status:
                    self.on_status(f"live ASR error: {e}")
                if self.stats["failures"] >= self.max_failures:
                    if self.on_status:
                        self.on_status("live ASR keeps failing — "
                                       "live subtitles stopped")
                    break
        self._stopped.set()

    def _handle(self, kind, payload):
        if kind == "audio":
            self.backend.accept(payload)
            self._maybe_partial()
        elif kind == "commit":
            self._commit(payload)
        elif kind == "flush":
            with self._flock:
                segs = self.segmenter.flush()
            for seg in segs:
                self._commit(seg)
            self._maybe_partial(force=True)

    def _maybe_partial(self, force: bool = False):
        if not (self.backend.supports_partials and self.on_partial):
            return
        now = time.monotonic()
        if not force and now - self._last_partial_at < self.partial_every:
            return
        text = clean_text(self.backend.partial() or "")
        self._last_partial_at = now
        if text and text != self._last_partial_text:
            self._last_partial_text = text
            self.stats["partials"] += 1
            self.on_partial(text)

    def _commit(self, seg):
        text = clean_text(self.backend.flush(seg["audio"]) or "")
        speaker = -1
        if self.tracker is not None:
            try:
                speaker = self.tracker.assign(seg["audio"], self.sr)
            except Exception:
                log.exception("online speaker assign failed")
        if not text:
            self._last_partial_text = ""
            return
        lat = round(time.monotonic() - seg["wall_end"], 3)
        self._lat.append(lat)
        utt = {"start": seg["start"], "end": seg["end"], "text": text,
               "speaker": speaker}
        with self._ustop:
            self.utterances.append(utt)
        self.stats["utterances"] += 1
        self.stats["last_latency"] = lat
        self.stats["avg_latency"] = round(sum(self._lat) / len(self._lat), 3)
        self._last_partial_text = ""
        if self.on_utterance:
            self.on_utterance(utt)

    # -- teardown -----------------------------------------------------------
    def stop(self, flush: bool = True, timeout: float = 15.0):
        """Commit any open utterance, drain the queue, stop the worker.
        Returns the full utterance list. Safe to call more than once."""
        already = self._stopped.is_set()
        if not already:
            if flush:
                try:
                    self._q.put(("flush", None), timeout=2)
                except queue.Full:
                    pass
            try:
                self._q.put(("sentinel", None), timeout=2)
            except queue.Full:
                self._q = queue.Queue()     # pathological; drop the backlog
                if flush:                   # ...but never drop the final commit
                    self._q.put_nowait(("flush", None))
                self._q.put(("sentinel", None))
        self._thread.join(timeout)
        try:
            self.backend.close()
        except Exception:
            log.debug("backend close failed", exc_info=True)
        with self._ustop:
            return list(self.utterances)

    def snapshot(self) -> dict:
        with self._ustop:
            return {"backend": self.backend.description,
                    "language": getattr(self.backend, "language", None),
                    "utterances": len(self.utterances),
                    "speakers": (self.tracker.speaker_count
                                 if self.tracker else 0),
                    **self.stats,
                    "segmenter": dict(self.segmenter.stats),
                    "running": not self._stopped.is_set()}
