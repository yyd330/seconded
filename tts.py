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
  SECONDED_TTS_BACKEND   off (default) | sherpa | http | fake
  SECONDED_TTS_MODEL     sherpa model dir
  SECONDED_TTS_URL       /v1/audio/speech endpoint for the http backend
"""
import importlib.util
import io
import logging
import math
import os
import struct
import threading
import time
import wave

log = logging.getLogger("tts")


def _wav_bytes(samples, sr: int) -> bytes:
    """float32 mono [-1, 1] -> 16-bit PCM WAV bytes."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        frames = bytearray()
        for s in samples:
            v = max(-1.0, min(1.0, float(s)))
            frames += struct.pack("<h", int(v * 32767))
        w.writeframes(bytes(frames))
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
    """sherpa-onnx OfflineTTS from a local model directory. Loader tries the
    Kokoro, Matcha and VITS layouts in order (int8 files preferred); voice ==
    a numeric speaker id (sid)."""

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

    def load(self):
        import sherpa_onnx
        # class was spelled OfflineTts in some releases
        cls = getattr(sherpa_onnx, "OfflineTTS",
                      None) or getattr(sherpa_onnx, "OfflineTts", None)
        if cls is None:
            raise RuntimeError("sherpa_onnx.OfflineTTS not found — upgrade "
                               "the sherpa-onnx package (>=1.10)")
        d = self.model_dir
        if not d or not os.path.isdir(d):
            raise RuntimeError(
                "sherpa TTS needs a local model dir (--tts-model / "
                "SECONDED_TTS_MODEL): a sherpa-onnx Kokoro/Matcha/VITS layout")
        tokens = os.path.join(d, "tokens.txt")
        if not os.path.isfile(tokens):
            raise RuntimeError(f"{d!r} has no tokens.txt — not a "
                               "sherpa-onnx TTS model dir")
        t0 = time.time()
        errs = []
        kokoro = self._pick(["kokoro-int8*.onnx", "kokoro*.onnx",
                             "model.onnx", "model_int8.onnx"])
        voices = self._pick(["voices.bin"])
        try:
            if voices:
                self.tts = cls.from_kokoro(
                    tokens=tokens, data_dir=d, model=kokoro, voices=voices,
                    num_threads=2)
            else:
                matcha_voc = self._pick(["*hifigan*.onnx", "*vocoder*.onnx"])
                matcha_am = self._pick(["*acoustic*.onnx"])
                if matcha_am and matcha_voc:
                    self.tts = cls.from_matcha(
                        tokens=tokens, data_dir=d,
                        model=matcha_am, vocoder=matcha_voc, num_threads=2)
                else:
                    vits = self._pick(["model.onnx", "model_int8.onnx",
                                       "*.onnx"])
                    self.tts = cls.from_vits(
                        tokens=tokens, data_dir=d, model=vits, num_threads=2)
        except (TypeError, AttributeError, RuntimeError) as e:
            errs.append(str(e))
            raise RuntimeError(
                f"could not load sherpa TTS model {d!r}: {errs[0]}. Check the "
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
        return f"sherpa-onnx TTS ({self.model_dir or 'unset'})"


def available(kind: str) -> bool:
    kind = (kind or "").lower()
    if kind == "fake":
        return True
    if kind == "sherpa":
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
    if kind == "sherpa":
        return SherpaTTSBackend(model_dir=model)
    if kind == "http":
        return HTTPTTSBackend(url=url)
    raise ValueError(f"unknown TTS backend {kind!r} (off | sherpa | http | fake)")


if __name__ == "__main__":
    import sys
    # tiny demo: python tts.py "hello" > out.wav
    b = FakeTTSBackend()
    sys.stdout.buffer.write(b.synth(sys.argv[1] if len(sys.argv) > 1 else "hello world"))
