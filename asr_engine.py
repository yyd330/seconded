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

"""Pluggable ASR engine.

Backends (registry: BACKENDS):
  qwen            Qwen3-ASR (default) + ForcedAligner, via the `qwen-asr` package.
  faster-whisper  Any faster-whisper / Whisper model (large-v3, distil-*,
                  Systran/faster-whisper-* CT2 repos, local dirs, ...).

Select with env vars (or the matching CLI flags on server.py):
  ASR_BACKEND   qwen | faster-whisper          (default: qwen)
  ASR_MODEL     HF repo id or local model dir  (default: Qwen/Qwen3-ASR-1.7B)
  ASR_ALIGNER   qwen backend only: forced aligner for word timestamps
  ASR_DEVICE    cpu | cuda | mps — default "auto": MPS on Apple Silicon
                (qwen backend), else CPU

Both backends expose the same API:
  transcribe(audio, sr, language=None)                 -> (language, text)
  transcribe_with_timestamps(audio, sr, language=None) -> (language, text, items)
    items: objects with .start_time / .end_time / .text in global seconds.
  ASREngine(live_mode=True) marks a low-latency lane instance (greedy decode,
    no VAD/timestamps); .last_detection() then reports the last auto-detected
    language + its confidence so callers can keep short clips language-stable.

Qwen long-audio note: Qwen3-ASR degrades (garbage output) when a single input
exceeds ~70 s, so the qwen backend splits audio into <= SAFE_CHUNK_SEC pieces
at low-energy boundaries and offsets timestamps back to global time.
faster-whisper handles long audio natively (no splitting needed).
"""
import logging
import os
import sys
import threading
import time
from types import SimpleNamespace


def join_text(a: str, b: str) -> str:
    """Concatenate ASR/aligner fragments the way the language wants: no space
    at CJK boundaries (the forced aligner emits one item per Chinese
    character — `" ".join` would write 就 是 这), a single space elsewhere."""

    def _cjk(ch: str) -> bool:
        o = ord(ch)
        return (0x3040 <= o <= 0x30FF or 0x3400 <= o <= 0x4DBF or
                0x4E00 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF or
                0xF900 <= o <= 0xFAFF or 0x3000 <= o <= 0x303F or
                0xFF00 <= o <= 0xFFEF)
    if not a:
        return b
    if not b:
        return a
    if _cjk(a[-1]) or _cjk(b[0]):
        return a + b
    return a + " " + b

log = logging.getLogger("asr")

# Defaults — overridable per-instance (CLI) or via env vars in ASREngine().
DEFAULT_BACKEND = "qwen"
DEFAULT_MODEL = {"qwen": "Qwen/Qwen3-ASR-1.7B",
                 "faster-whisper": "Systran/faster-whisper-large-v3"}
DEFAULT_ALIGNER = "Qwen/Qwen3-ForcedAligner-0.6B"

# Keep each Qwen ASR call comfortably under the model's reliable range
# (45 s worked, 149 s produced garbage). 45 s leaves margin.
SAFE_CHUNK_SEC = 45


class BaseASRBackend:
    """Interface both backends implement.

    `live_mode` marks a low-latency instance used by the live lane: utterance
    sized clips, greedy decoding, no internal VAD/timestamps — and the last
    detected language stays readable via last_language/last_language_probability
    so the caller can keep short clips on a stable language (see live.py)."""

    def __init__(self, model: str, device: str = "cpu", aligner: str = None,
                 live_mode: bool = False):
        self.model_id = model
        self.device = device
        self.aligner_id = aligner
        self.live_mode = live_mode
        self.model = None
        self.last_language = None
        self.last_language_probability = 0.0

    def load(self):
        raise NotImplementedError

    def transcribe(self, audio, sr: int = 16000, language=None):
        raise NotImplementedError

    def transcribe_with_timestamps(self, audio, sr: int = 16000, language=None):
        raise NotImplementedError

    @property
    def description(self) -> str:
        return f"{self.model_id} ({type(self).__name__}, {self.device})"


class QwenASRBackend(BaseASRBackend):
    """Qwen3-ASR + optional ForcedAligner (word timestamps)."""

    def load(self):
        import torch
        from qwen_asr import Qwen3ASRModel
        t0 = time.time()
        log.info("loading ASR %s (aligner: %s) ...", self.model_id,
                 self.aligner_id or "none")
        kwargs = {}
        if self.aligner_id:
            kwargs["forced_aligner"] = self.aligner_id
            kwargs["forced_aligner_kwargs"] = dict(dtype=torch.bfloat16,
                                                   device_map=self.device)
        self.model = Qwen3ASRModel.from_pretrained(
            self.model_id, dtype=torch.bfloat16, device_map=self.device,
            max_inference_batch_size=2, max_new_tokens=4096, **kwargs)
        log.info("ASR ready in %.1fs", time.time() - t0)

    # ------------------------------------------------------------------ helpers

    def _chunks(self, audio, sr: int):
        """Split into (chunk_wav, offset_sec) pieces <= SAFE_CHUNK_SEC.
        Uses the package's low-energy-boundary splitter; a single chunk is
        returned for short audio."""
        from qwen_asr.inference.utils import split_audio_into_chunks
        if len(audio) / sr <= SAFE_CHUNK_SEC:
            return [(audio, 0.0)]
        parts = split_audio_into_chunks(wav=audio, sr=sr, max_chunk_sec=SAFE_CHUNK_SEC)
        log.info("splitting %.1fs audio into %d chunks (<= %ds each)",
                 len(audio) / sr, len(parts), SAFE_CHUNK_SEC)
        return parts

    @staticmethod
    def _offset_items(items, offset: float):
        """Shift aligner items to global time; returns SimpleNamespace list."""
        out = []
        for it in (items or []):
            st = getattr(it, "start_time", None)
            en = getattr(it, "end_time", None)
            tx = str(getattr(it, "text", "")).strip()
            if st is None and isinstance(it, (tuple, list)) and len(it) >= 3:
                st, en, tx = it[0], it[1], str(it[2]).strip()
            if st is None or en is None:
                continue
            out.append(SimpleNamespace(start_time=round(float(st) + offset, 3),
                                       end_time=round(float(en) + offset, 3),
                                       text=tx))
        return out

    # ------------------------------------------------------------------ API

    def transcribe(self, audio, sr: int = 16000, language=None):
        if self.model is None:
            raise RuntimeError("ASR model not loaded")
        t0 = time.time()
        parts = self._chunks(audio, sr)
        texts, langs = [], []
        for wav, _off in parts:
            r = self.model.transcribe(audio=(wav, sr), language=language)[0]
            if (r.text or "").strip():
                texts.append(r.text.strip())
                langs.append(r.language)
        from qwen_asr.inference.utils import merge_languages
        log.info("transcribed %.1fs audio (%d chunk%s) in %.1fs",
                 len(audio) / sr, len(parts), "s" if len(parts) != 1 else "",
                 time.time() - t0)
        return (merge_languages(langs) if langs else ""), "".join(texts)

    def transcribe_with_timestamps(self, audio, sr: int = 16000, language=None):
        if self.model is None:
            raise RuntimeError("ASR model not loaded")
        t0 = time.time()
        parts = self._chunks(audio, sr)
        texts, langs, all_items = [], [], []
        for wav, off in parts:
            r = self.model.transcribe(
                audio=(wav, sr), language=language,
                return_time_stamps=bool(self.aligner_id))[0]
            txt = (r.text or "").strip()
            if not txt:
                continue
            texts.append(txt)
            langs.append(r.language)
            all_items.extend(self._offset_items(
                getattr(r, "time_stamps", None), off))
        from qwen_asr.inference.utils import merge_languages
        log.info("timestamped %.1fs audio (%d chunk%s) in %.1fs",
                 len(audio) / sr, len(parts), "s" if len(parts) != 1 else "",
                 time.time() - t0)
        return (merge_languages(langs) if langs else ""), "".join(texts), all_items


class FasterWhisperBackend(BaseASRBackend):
    """Any faster-whisper (CTranslate2) model: large-v3, distil-large-v3,
    quantized CT2 repos, or a local directory. Timestamps come from
    word_timestamps; no separate aligner needed."""

    def load(self):
        from faster_whisper import WhisperModel
        t0 = time.time()
        log.info("loading faster-whisper model %s on %s ...",
                 self.model_id, self.device)
        # compute type per device: MPS wants float16; on CPU, CT2's "auto"
        # picks int8 — which is *slower* than plain float on ARM64 (measured
        # 2x on Apple Silicon), while x86 AVX/AMX int8 stays the fast path.
        candidates = [(self.device, self._compute_type(self.device))]
        if self.device == "mps":
            # CT2's MPS backend is still labelled experimental: if this
            # model/binary combo cannot run there, never sink the live lane.
            candidates.append(("cpu", self._compute_type("cpu")))
        err = None
        for device, compute_type in candidates:
            try:
                self.model = WhisperModel(self.model_id, device=device,
                                          compute_type=compute_type)
                self.device = device
                break
            except Exception as e:          # noqa: BLE001 — retry next candidate
                err = e
                log.warning("faster-whisper on %s/%s failed (%s)",
                            device, compute_type, e)
        if self.model is None:
            raise err
        log.info("ASR ready in %.1fs", time.time() - t0)

    @staticmethod
    def _compute_type(device: str) -> str:
        if device == "mps":
            return "float16"
        return "default" if sys.platform == "darwin" else "auto"

    def _segments(self, audio, sr, language):
        if sr != 16000:
            import librosa
            import numpy as np
            audio = librosa.resample(np.asarray(audio, dtype="float32"),
                                     orig_sr=sr, target_sr=16000)
        if self.live_mode:
            # per-utterance clips from the live segmenter: greedy decode, the
            # VAD already ran upstream, timestamps are nobody's business at
            # ~1 s commit latency (word timestamps roughly double the decode)
            kwargs = dict(word_timestamps=False, vad_filter=False,
                          beam_size=1, temperature=0.0)
        else:
            kwargs = dict(word_timestamps=True, vad_filter=True)
        seg_iter, info = self.model.transcribe(audio, language=language or None,
                                               **kwargs)
        self.last_language = (info.language or None) if info is not None else None
        self.last_language_probability = float(
            getattr(info, "language_probability", 0.0) or 0.0)
        return seg_iter, (info.language or "")

    @staticmethod
    def _collect(seg_iter):
        texts, items = [], []
        for seg in seg_iter:
            txt = (seg.text or "").strip()
            if not txt:
                continue
            texts.append(txt)
            for w in (seg.words or []):
                items.append(SimpleNamespace(start_time=round(float(w.start), 3),
                                             end_time=round(float(w.end), 3),
                                             text=w.word.strip()))
        return texts, items

    def transcribe(self, audio, sr: int = 16000, language=None):
        if self.model is None:
            raise RuntimeError("ASR model not loaded")
        t0 = time.time()
        seg_iter, lang = self._segments(audio, sr, language)
        texts, _ = self._collect(seg_iter)
        log.info("transcribed %.1fs audio in %.1fs", len(audio) / sr, time.time() - t0)
        return lang, " ".join(texts)

    def transcribe_with_timestamps(self, audio, sr: int = 16000, language=None):
        if self.model is None:
            raise RuntimeError("ASR model not loaded")
        t0 = time.time()
        seg_iter, lang = self._segments(audio, sr, language)
        texts, items = self._collect(seg_iter)
        log.info("timestamped %.1fs audio in %.1fs", len(audio) / sr, time.time() - t0)
        return lang, " ".join(texts), items


BACKENDS = {
    "qwen": QwenASRBackend,
    "faster-whisper": FasterWhisperBackend,
    # friendly aliases
    "faster_whisper": FasterWhisperBackend,
    "whisper": FasterWhisperBackend,
}


def auto_device(backend_name: str, live_mode: bool = False) -> str:
    """Resolve the default execution device: the Apple Silicon GPU (MPS) for
    the torch/qwen backend when present — measured ~6x faster than CPU on an
    M2 Pro with identical output — otherwise CPU. CUDA stays opt-in via
    --asr-device (its device_map semantics differ); faster-whisper/CT2 has
    its own device handling, so it keeps the plain default.

    Exception: the LIVE faster-whisper lane defaults to CT2's MPS backend on
    Apple Silicon (measured 2026-12-03: whisper large-v3-turbo 2.4 s/clip on
    MPS vs 9.7 s on this machine's CPU — CT2's int8 path is slower than
    float32 on ARM64, so the CPU default there is plain float)."""
    if backend_name == "qwen":
        try:
            import torch
            if torch.backends.mps.is_available():
                return "mps"
        except Exception:
            pass                       # torch missing/old -> cpu fallback
    elif live_mode and backend_name in ("faster-whisper", "faster_whisper",
                                        "whisper") and sys.platform == "darwin":
        return "mps"
    return "cpu"


class ASREngine:
    """Thread-safe facade over a selectable ASR backend.

    backend/model/aligner/device resolve as: explicit arg > env var
    (ASR_BACKEND / ASR_MODEL / ASR_ALIGNER / ASR_DEVICE) > default.
    """

    def __init__(self, backend: str = None, model: str = None,
                 aligner: str = None, device: str = None,
                 live_mode: bool = False):
        self._lock = threading.Lock()  # one transcription at a time
        self.live_mode = bool(live_mode)
        self.backend_name = (backend or os.environ.get("ASR_BACKEND")
                             or DEFAULT_BACKEND).lower()
        if self.backend_name not in BACKENDS:
            raise ValueError(f"unknown ASR backend {self.backend_name!r}; "
                             f"choose one of: {', '.join(sorted(BACKENDS))}")
        self.model_id = (model or os.environ.get("ASR_MODEL")
                         or DEFAULT_MODEL[self.backend_name])
        self.aligner_id = (aligner if aligner is not None
                           else os.environ.get("ASR_ALIGNER", DEFAULT_ALIGNER))
        if self.aligner_id == "none":
            self.aligner_id = None
        self.device = (device or os.environ.get("ASR_DEVICE")
                       or auto_device(self.backend_name, self.live_mode)).lower()
        self._backend = None  # constructed on first load

    @property
    def model(self):
        """Back-compat: server checks `engine.model is None` to know if loaded."""
        return self._backend.model if self._backend else None

    @model.setter
    def model(self, value):
        # setter counterpart of the property above: assigning is never right
        if self._backend is None and value is not None:
            raise RuntimeError("set the backend via ASREngine(backend=...)")

    @property
    def loaded(self) -> bool:
        return bool(self._backend and self._backend.model is not None)

    @property
    def description(self) -> str:
        return (f"{self.model_id} via {self.backend_name} ({self.device})"
                + (f" + {self.aligner_id}" if self.aligner_id
                   and self.backend_name == "qwen" else ""))

    def load_final(self):
        """Load the configured backend (idempotent)."""
        with self._lock:
            if self._backend is None:
                cls = BACKENDS[self.backend_name]
                self._backend = cls(self.model_id, device=self.device,
                                    aligner=self.aligner_id,
                                    live_mode=self.live_mode)
            if self._backend.model is None:
                self._backend.load()

    def last_detection(self):
        """(language, probability) of the last transcribe() on a backend that
        detects language itself (faster-whisper); ('', 0.0) otherwise."""
        b = self._backend
        if b is None:
            return "", 0.0
        return (getattr(b, "last_language", None) or "",
                float(getattr(b, "last_language_probability", 0.0) or 0.0))

    def configure(self, backend=None, model=None, aligner=None, device=None):
        """Override selection before first load (used by server CLI flags)."""
        if self.loaded:
            raise RuntimeError("cannot reconfigure ASR after load")
        if backend:
            self.backend_name = backend.lower()
            if self.backend_name not in BACKENDS:
                raise ValueError(f"unknown ASR backend {backend!r}; "
                                 f"choose one of: {', '.join(sorted(BACKENDS))}")
        if model:
            self.model_id = model
        if aligner is not None:
            self.aligner_id = None if aligner in ("", "none") else aligner
        if device:
            self.device = device.lower()

    # the shared ASR API (see module docstring); server + live lane call these
    def transcribe(self, audio, sr: int = 16000, language=None):
        if not self.loaded:
            raise RuntimeError("ASR model not loaded")
        with self._lock:
            return self._backend.transcribe(audio, sr, language)

    def transcribe_with_timestamps(self, audio, sr: int = 16000, language=None):
        if not self.loaded:
            raise RuntimeError("ASR model not loaded")
        with self._lock:
            return self._backend.transcribe_with_timestamps(audio, sr, language)
