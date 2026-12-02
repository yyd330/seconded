#!/usr/bin/env python3
"""Unit tests for live.py — the streaming live pipeline (issue #2).

Covers: energy-VAD segmentation, forced long-utterance commits, pipeline
event flow with a scripted backend, stop-flush, failure cutoff, the online
speaker tracker, and the server wiring (live kind resolution, pipeline
teardown on session reuse, /api/live). No models, no network.
Run with: python tests/test_live.py
"""
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import live

SR = 16000
_rng = np.random.default_rng(7)


def speech(seconds: float, amp: float = 0.3) -> np.ndarray:
    """Band-ish noise burst well above the VAD floor."""
    n = int(seconds * SR)
    x = _rng.uniform(-1.0, 1.0, n).astype(np.float32) * amp
    # amplitude modulation ~4 Hz to look more like speech envelopes
    env = 0.6 + 0.4 * np.sin(2 * np.pi * 4 * np.arange(n) / SR)
    return (x * env).astype(np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * SR), np.float32)


def tone(seconds: float, freq: float) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    return (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)


# ------------------------------------------------------------------ text

def test_clean_text():
    print("Testing text cleanup...")
    assert live.clean_text("你 好  world") == "你好 world"
    assert live.clean_text("  a\t\tb ") == "a b"
    assert live.clean_text("") == ""
    print("  OK")


# ------------------------------------------------------------------ segmenter

def test_segmenter_boundaries():
    print("Testing segmenter boundaries...")
    seg = live.SpeechSegmenter()
    out = []
    pattern = [(0.3, False), (1.0, True), (0.8, False), (1.0, True),
               (0.8, False), (0.15, True), (0.8, False)]
    for dur, is_speech in pattern:
        audio = speech(dur) if is_speech else silence(dur)
        for i in range(0, len(audio), int(0.1 * SR)):
            out.extend(seg.feed(audio[i:i + int(0.1 * SR)]))
    out.extend(seg.flush())
    assert len(out) == 2, f"expected 2 utterances, got {len(out)}"
    # blip below min_speech_s was dropped, not emitted
    assert seg.stats["dropped_blips"] == 1
    # first utterance starts near the speech onset (with pre-roll)
    assert 0.1 <= out[0]["start"] <= 0.35, out[0]["start"]
    assert 1.2 <= out[0]["end"] <= 1.5, out[0]["end"]
    # second utterance begins after the first silence gap (minus pre-roll)
    assert 1.9 <= out[1]["start"] <= 2.4, out[1]["start"]
    assert all(len(u["audio"]) > 0.5 * SR for u in out)
    print("  OK")


def test_segmenter_forces_long_monologue():
    print("Testing monologue force-commit...")
    seg = live.SpeechSegmenter()
    out = []
    audio = speech(13.5)
    for i in range(0, len(audio), int(0.2 * SR)):
        out.extend(seg.feed(audio[i:i + int(0.2 * SR)]))
    assert seg.stats["forced"] >= 1, "no forced commit in a 13.5 s monologue"
    assert any(u["end"] - u["start"] > 11.0 for u in out)
    print("  OK")


# ------------------------------------------------------------------ pipeline

class Recorder:
    def __init__(self):
        self.partials, self.utterances, self.statuses = [], [], []

    def __call__(self, what):
        def cb(x):
            getattr(self, what).append(x)
        return cb


def _pipeline(rec, backend=None, tracker=None, **kw):
    b = backend or live.ScriptedLiveBackend()
    return live.LivePipeline(b, tracker=tracker, partial_every=0.0,
                             on_partial=rec("partials"),
                             on_utterance=rec("utterances"),
                             on_status=rec("statuses"), **kw)


def _feed_pattern(pl):
    pattern = [(0.3, False), (1.0, True), (0.8, False), (1.0, True),
               (0.8, False)]
    for dur, is_speech in pattern:
        audio = speech(dur) if is_speech else silence(dur)
        for i in range(0, len(audio), int(0.2 * SR)):
            pl.feed(audio[i:i + int(0.2 * SR)])
            time.sleep(0.001)   # let the worker keep up in order


def test_pipeline_events():
    print("Testing pipeline event flow...")
    rec = Recorder()
    pl = _pipeline(rec)
    _feed_pattern(pl)
    utts = pl.stop()
    assert rec.partials, "no partial events emitted"
    assert len(utts) == 2, f"expected 2 utterances, got {len(utts)}"
    assert utts[0]["text"] == "hello there", utts[0]
    assert utts[1]["text"] == "second line", utts[1]
    assert utts[0]["speaker"] == -1            # no tracker configured
    st = pl.snapshot()
    assert st["utterances"] == 2 and st["running"] is False
    assert st["last_latency"] is not None and st["last_latency"] >= 0
    print("  OK")


def test_pipeline_flush_on_stop():
    print("Testing stop() flushes the open utterance...")
    rec = Recorder()
    pl = _pipeline(rec)
    audio = speech(1.2)
    for i in range(0, len(audio), int(0.2 * SR)):
        pl.feed(audio[i:i + int(0.2 * SR)])
    utts = pl.stop(flush=True)
    assert len(utts) == 1, f"open utterance lost on stop: {utts}"
    assert utts[0]["text"] == "hello there"
    print("  OK")


def test_pipeline_failure_cutoff():
    print("Testing failure cutoff...")

    class Boom(live.LiveBackend):
        name = "boom"

        def accept(self, pcm):
            raise RuntimeError("backend exploded")

        def flush(self, segment):
            return ""

    rec = Recorder()
    pl = _pipeline(rec, backend=Boom(), max_failures=2)
    for _ in range(6):
        pl.feed(speech(0.3))
    pl.stop(timeout=5)
    assert rec.statuses and any("keeps failing" in s["msg"] if isinstance(s, dict)
                                else "keeps failing" in str(s) for s in rec.statuses) \
        or pl.stats["failures"] >= 2, rec.statuses
    assert pl.stats["failures"] >= 2
    print("  OK")


# ------------------------------------------------------------------ speakers

def _freq_embedder(audio, sr=SR):
    """Fake voice embedding: one-hot bin of the dominant frequency."""
    spec = np.abs(np.fft.rfft(np.asarray(audio) * np.hanning(len(audio))))
    freqs = np.fft.rfftfreq(len(audio), 1.0 / sr)
    v = np.zeros(4, np.float32)
    v[int(np.clip(freqs[int(spec.argmax())] // 250, 0, 3))] = 1.0
    return v


def test_online_speaker_tracker():
    print("Testing online speaker tracker...")
    tr = live.OnlineSpeakerTracker(_freq_embedder)
    a1 = tr.assign(tone(1.0, 300))
    a2 = tr.assign(tone(1.0, 310))          # same voice -> same speaker
    b1 = tr.assign(tone(1.0, 1200))         # different voice -> new speaker
    a3 = tr.assign(tone(1.0, 295))
    assert a1 == 0 and a2 == 0 and a3 == 0, (a1, a2, a3)
    assert b1 == 1, b1
    assert tr.speaker_count == 2
    assert tr.assign(tone(0.05, 300)) == -1  # too short: no opinion
    print("  OK")


def test_tracker_with_pipeline_labels_utterances():
    print("Testing tracker wired into the pipeline...")
    rec = Recorder()
    tr = live.OnlineSpeakerTracker(_freq_embedder)
    pl = _pipeline(rec, tracker=tr)
    for burst in (tone(1.0, 300), tone(1.0, 1200)):
        for i in range(0, len(burst), int(0.2 * SR)):
            pl.feed(burst[i:i + int(0.2 * SR)])
        for i in range(0, len(silence(0.8)), int(0.2 * SR)):
            pl.feed(silence(0.2))
    utts = pl.stop()
    assert len(utts) == 2, utts
    assert utts[0]["speaker"] == 0 and utts[1]["speaker"] == 1, utts
    print("  OK")


# ------------------------------------------------------------------ server

def test_server_live_wiring():
    print("Testing server live wiring...")
    import server
    server.engine.load_final = lambda: None
    server.app.config["TESTING"] = True
    c = server.app.test_client()

    server._reuse_session()
    server.LIVE_BACKEND = "off"
    assert server._live_kind() == "off"
    r = c.get("/api/live")
    assert r.status_code == 200 and r.get_json()["enabled"] is False

    server.LIVE_BACKEND = "auto"
    expected = "sherpa" if live.sherpa_available() else "off"
    assert server._live_kind() == expected

    # fake backend end-to-end through the server helpers
    server.LIVE_BACKEND = "fake"
    try:
        pl = server._start_live_pipeline()
        assert pl is not None and server._live_kind() == "fake"
        server.session.live = pl
        r = c.get("/api/live")
        assert r.get_json()["enabled"] is True and r.get_json()["running"] is True
        # session reuse must stop the old pipeline, never leak it forward
        server._reuse_session()
        assert server.session.live is None
        assert pl.snapshot()["running"] is False
    finally:
        server.LIVE_BACKEND = "off"
        server._reuse_session()
    print("  OK")


if __name__ == "__main__":
    for fn in [test_clean_text, test_segmenter_boundaries,
               test_segmenter_forces_long_monologue, test_pipeline_events,
               test_pipeline_flush_on_stop, test_pipeline_failure_cutoff,
               test_online_speaker_tracker,
               test_tracker_with_pipeline_labels_utterances,
               test_server_live_wiring]:
        fn()
    print("\nAll live pipeline tests passed.")
