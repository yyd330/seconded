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

"""Server-side text-to-speech — issue #3 (phase 3 of the tier design).

Turns translated sentences into audio on the server so every participant's
clients can play dubbed/meeting audio without per-device model installs. The
tier design's TTS slot (Ming-3.0-tts / Qwen3-TTS / Kokoro) is reached through
these backends:

  sherpa   sherpa-onnx OfflineTTS with a local model dir (VITS/Kokoro/Matcha
           ONNX layouts; Kokoro-82M Apache-2.0 is the instant-preview model).
  http     any OpenAI-compatible /v1/audio/speech endpoint (SECONDED_TTS_URL)
           — the Custom/Advanced escape hatch, works today.
  fake     deterministic sine "speech" for tests and UI demos; no models.

Select with env vars (or flags on server.py):
  SECONDED_TTS_BACKEND   auto (default) | off | sherpa | http | fake
                         auto = sherpa when the sherpa-onnx package is
                         installed (the zh+en Kokoro int8 model is fetched
                         once on first use); synthesis still only runs while
                         a client opts into dubbed voice.
  SECONDED_TTS_MODEL     sherpa model dir (or HF repo id; default: auto)
  SECONDED_TTS_URL       /v1/audio/speech endpoint for the http backend
"""
import importlib.util
import io
import logging
import math
import os
import threading
import time
import wave

log = logging.getLogger("tts")

# sherpa-onnx Kokoro int8, multilingual (zh + en + ...): the auto-download
# default for the dubbing lane (Apache-2.0; see NOTICES.md)
DEFAULT_TTS_REPO = "csukuangfj/kokoro-int8-multi-lang-v1_1"
_TTS_PATTERNS = ["model.int8.onnx", "model.onnx", "tokens.txt", "voices.bin",
                 "lexicon-*.txt", "*.fst", "dict/*", "espeak-ng-data/*",
                 "LICENSE"]


def _wav_bytes(samples, sr: int) -> bytes:
    """float32 mono [-1, 1] -> 16-bit PCM WAV bytes."""
    import numpy as np
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        v = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
        w.writeframes((v * 32767.0).astype("<i2").tobytes())
    return buf.getvalue()


class TTSBackend:
    """synth(text, voice) -> WAV bytes (16-bit mono)."""

    name = "tts"

    def load(self):
        pass

    def synth(self, text: str, voice: str = None) -> bytes:
        raise NotImplementedError

    def voices(self):
        return []

    def close(self):
        pass

    @property
    def description(self) -> str:
        return self.name


class FakeTTSBackend(TTSBackend):
    """Deterministic speech-like blips for tests and demos: pitch follows the
    text hash, duration follows its length (0.04 s/char, 0.1–2.4 s)."""

    name = "fake"
    SR = 16000

    def __init__(self):
        self.calls = []
        self._lock = threading.Lock()

    def synth(self, text: str, voice: str = None) -> bytes:
        text = (text or "").strip()
        if not text:
            raise ValueError("empty text")
        dur = max(0.1, min(2.4, 0.04 * len(text)))
        f0 = 150 + (sum(map(ord, text)) % 12) * 25
        n = int(dur * self.SR)
        t = [i / self.SR for i in range(n)]
        env = [0.5 + 0.5 * math.sin(2 * math.pi * 3.5 * ti) for ti in t]
        samples = [0.28 * e * math.sin(2 * math.pi * f0 * ti)
                   for ti, e in zip(t, env)]
        with self._lock:
            self.calls.append(text)
        return _wav_bytes(samples, self.SR)

    @property
    def description(self) -> str:
        return "fake (test/demo tones)"


class HTTPTTSBackend(TTSBackend):
    """OpenAI-compatible /v1/audio/speech (works with several local servers
    and with sherpa-onnx's own node/python server builds)."""

    name = "http"

    def __init__(self, url: str = None, model: str = None,
                 default_voice: str = None, timeout: int = 60):
        self.url = url or os.environ.get("SECONDED_TTS_URL")
        self.model = model or os.environ.get("SECONDED_TTS_MODEL") or "tts-1"
        self.default_voice = default_voice or os.environ.get("SECONDED_TTS_VOICE")
        self.timeout = timeout
        self._lock = threading.Semaphore(1)   # single-slot local backend

    def load(self):
        if not self.url:
            raise RuntimeError("SECONDED_TTS_URL / --tts-url is required "
                               "for the http TTS backend")

    def synth(self, text: str, voice: str = None) -> bytes:
        import requests
        text = (text or "").strip()
        if not text:
            raise ValueError("empty text")
        payload = {"model": self.model, "input": text,
                   "voice": voice or self.default_voice or "alloy",
                   "response_format": "wav"}
        with self._lock:
            try:
                r = requests.post(self.url, json=payload, timeout=self.timeout)
            except requests.exceptions.RequestException as e:
                raise RuntimeError(f"TTS backend unreachable: {e}") from e
        if r.status_code != 200:
            raise RuntimeError(f"TTS backend returned {r.status_code}: "
                               f"{r.text[:160]}")
        return r.content

    @property
    def description(self) -> str:
        return f"{self.model} @ {self.url}"


class SherpaTTSBackend(TTSBackend):
    """sherpa-onnx OfflineTTS. `model_dir` may be a local directory or an HF
    repo id; when unset, DEFAULT_TTS_REPO (zh+en Kokoro int8) is fetched once
    to ~/.cache/seconded/models. Loader tries the Kokoro, Matcha and VITS
    layouts in order (int8 files preferred); voice == a numeric speaker id
    (sid)."""

    name = "sherpa"

    def __init__(self, model_dir: str = None):
        self.model_dir = model_dir or os.environ.get("SECONDED_TTS_MODEL")
        self.tts = None

    def _pick(self, patterns):
        import glob
        for pat in patterns:
            files = sorted(glob.glob(os.path.join(self.model_dir, pat)))
            ints = [f for f in files if "int8" in f]
            if ints or files:
                return (ints or files)[0]
        return None

    def _resolve_model_dir(self) -> str:
        """Local dir, explicit HF repo id, or the auto-download default."""
        d = self.model_dir
        if d and os.path.isdir(d):
            return d
        if d and "/" in d:                       # HF repo id
            repo = d
        elif d:
            raise RuntimeError(f"TTS model dir {d!r} does not exist")
        else:
            repo = DEFAULT_TTS_REPO
        dest = os.path.join(os.path.expanduser("~/.cache/seconded/models"),
                            "tts-" + repo.split("/")[-1])
        if not os.path.isfile(os.path.join(dest, "tokens.txt")):
            os.makedirs(dest, exist_ok=True)
            try:
                from huggingface_hub import snapshot_download
                log.info("downloading TTS model %s (one-time) ...", repo)
                snapshot_download(repo, allow_patterns=_TTS_PATTERNS,
                                  local_dir=dest)
            except Exception as e:
                raise RuntimeError(
                    f"TTS model {repo!r} not available locally and download "
                    f"failed: {e}. Pre-download it or point --tts-model / "
                    "SECONDED_TTS_MODEL at a local sherpa TTS model dir.") from e
        return dest

    def load(self):
        import sherpa_onnx
        # class was spelled OfflineTts in some releases
        cls = getattr(sherpa_onnx, "OfflineTTS",
                      None) or getattr(sherpa_onnx, "OfflineTts", None)
        if cls is None:
            raise RuntimeError("sherpa_onnx.OfflineTTS not found — upgrade "
                               "the sherpa-onnx package (>=1.10)")
        self.model_dir = self._resolve_model_dir()
        d = self.model_dir
        tokens = os.path.join(d, "tokens.txt")
        if not os.path.isfile(tokens):
            raise RuntimeError(f"{d!r} has no tokens.txt — not a "
                               "sherpa-onnx TTS model dir")
        t0 = time.time()
        kokoro = self._pick(["kokoro-int8*.onnx", "kokoro*.onnx",
                             "model.int8.onnx", "model.onnx", "model_int8.onnx"])
        voices = self._pick(["voices.bin"])

        def _mk(cls_name, **kw):
            """Build a sherpa model config; tolerate field renames across
            sherpa-onnx versions by setting only attributes that exist."""
            c = getattr(sherpa_onnx, cls_name)()
            for k, v in kw.items():
                if v is None:
                    continue
                if hasattr(c, k):
                    setattr(c, k, v)
                else:
                    log.debug("sherpa TTS config %s has no field %r", cls_name, k)
            return c

        try:
            import glob
            lex = ",".join(sorted(glob.glob(os.path.join(d, "lexicon-*.txt"))))
            dict_dir = os.path.join(d, "dict")
            dict_dir = dict_dir if os.path.isdir(dict_dir) else None
            espeak = os.path.join(d, "espeak-ng-data")
            espeak = espeak if os.path.isdir(espeak) else None
            model_field = None
            if voices:
                kc = _mk("OfflineTtsKokoroModelConfig", model=kokoro,
                         voices=voices, tokens=tokens,
                         data_dir=espeak or d, lexicon=lex, dict_dir=dict_dir)
                model_field = ("kokoro", kc)
            else:
                matcha_voc = self._pick(["*hifigan*.onnx", "*vocoder*.onnx"])
                matcha_am = self._pick(["*acoustic*.onnx"])
                if matcha_am and matcha_voc:
                    mc = _mk("OfflineTtsMatchaModelConfig",
                             acoustic_model=matcha_am, vocoder=matcha_voc,
                             tokens=tokens, data_dir=espeak or d, lexicon=lex,
                             dict_dir=dict_dir)
                    model_field = ("matcha", mc)
                else:
                    vc = _mk("OfflineTtsVitsModelConfig",
                             model=self._pick(["model.onnx", "model_int8.onnx",
                                               "*.onnx"]),
                             tokens=tokens, data_dir=espeak or d, lexicon=lex,
                             dict_dir=dict_dir)
                    model_field = ("vits", vc)
            mcfg = sherpa_onnx.OfflineTtsModelConfig()
            if hasattr(mcfg, "num_threads"):
                mcfg.num_threads = 2
            setattr(mcfg, model_field[0], model_field[1])
            cfg = sherpa_onnx.OfflineTtsConfig()
            cfg.model = mcfg
            if hasattr(cfg, "max_num_seqs"):
                cfg.max_num_seqs = 2
            self.tts = cls(cfg)
        except (TypeError, AttributeError, RuntimeError) as e:
            raise RuntimeError(
                f"could not load sherpa TTS model {d!r}: {e}. Check the "
                "model layout against your sherpa-onnx version.") from e
        log.info("TTS ready in %.1fs (%s)", time.time() - t0,
                 os.path.basename(d))

    def synth(self, text: str, voice: str = None) -> bytes:
        text = (text or "").strip()
        if self.tts is None:
            raise RuntimeError("TTS not loaded")
        if not text:
            raise ValueError("empty text")
        sid = 0
        if voice is not None:
            try:
                sid = int(voice)
            except ValueError:
                pass
        audio = self.tts.generate(text, sid=sid, speed=1.0)
        return _wav_bytes(audio.samples, audio.sample_rate)

    @property
    def description(self) -> str:
        d = self.model_dir or f"auto: {DEFAULT_TTS_REPO.split('/')[-1]}"
        return f"sherpa-onnx TTS ({os.path.basename(d)})"


def available(kind: str) -> bool:
    kind = (kind or "").lower()
    if kind == "fake":
        return True
    if kind == "sherpa":
        return importlib.util.find_spec("sherpa_onnx") is not None
    if kind == "auto":
        return importlib.util.find_spec("sherpa_onnx") is not None
    if kind == "http":
        return bool(os.environ.get("SECONDED_TTS_URL"))
    return False


def create_backend(kind: str, model: str = None, url: str = None) -> "TTSBackend | None":
    kind = (kind or "").lower()
    if kind in ("", "off", "none"):
        return None
    if kind == "fake":
        return FakeTTSBackend()
    if kind in ("sherpa", "auto"):
        return SherpaTTSBackend(model_dir=model)
    if kind == "http":
        return HTTPTTSBackend(url=url)
    raise ValueError(f"unknown TTS backend {kind!r} "
                     "(off | auto | sherpa | http | fake)")


if __name__ == "__main__":
    import sys
    # tiny demo: python tts.py "hello" > out.wav
    b = FakeTTSBackend()
    sys.stdout.buffer.write(b.synth(sys.argv[1] if len(sys.argv) > 1 else "hello world"))
