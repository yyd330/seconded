#!/usr/bin/env python3
"""Unit tests for voices.py — pre-enrolled voice profiles + consent (#4).

Covers: enroll/list/match/delete round-trip, the consent invariant (no
consent record -> never dubbable), validation, harvest enrollment, and the
server wiring (/api/voices CRUD, speaker->voice matching feeding the dubbing
lane with the enrolled voice id). Run with: python tests/test_voices.py
"""
import io as _io
import json
import os
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="seconded-voices-test-")
os.environ["SECONDED_VOICES_DIR"] = os.path.join(_TMP, "voices")

import voices                                          # noqa: E402

SR = 16000


def tone(seconds, freq):
    t = np.arange(int(seconds * SR)) / SR
    return (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def freq_embedder(audio, sr=SR):
    spec = np.abs(np.fft.rfft(np.asarray(audio) * np.hanning(len(audio))))
    freqs = np.fft.rfftfreq(len(audio), 1.0 / sr)
    v = np.zeros(4, np.float32)
    v[int(np.clip(freqs[int(spec.argmax())] // 250, 0, 3))] = 1.0
    return v


voices.set_embedder(freq_embedder)


def wav_bytes(audio):
    import soundfile as sf
    buf = _io.BytesIO()
    sf.write(buf, audio, SR, format="WAV", subtype="PCM_16")
    return buf.getvalue()


# ------------------------------------------------------------------ core

def test_enroll_list_match_delete():
    print("Testing enroll/list/match/delete...")
    p = voices.enroll("Ann", tone(3.0, 300))
    assert p["sid"] >= 1000 and p["consent"]["method"] == "enrollment-recording"
    assert "embedding" not in voices.list_profiles()[0]
    assert voices.list_profiles()[0]["name"] == "ann"

    m = voices.match(freq_embedder(tone(2.0, 300)))
    assert m and m["name"] == "ann", m
    assert voices.match(freq_embedder(tone(2.0, 1200))) is None   # not enrolled

    assert voices.set_allow_live("ann", False)["allow_live"] is False
    assert voices.match(freq_embedder(tone(2.0, 300))) is None    # live off
    assert voices.set_allow_live("ann", True)["allow_live"] is True

    sid = p["sid"]
    assert voices.voice_for_embedding(freq_embedder(tone(2.0, 300))) == (str(sid), "ann")
    assert voices.delete("ann") is True
    assert voices.list_profiles() == []
    assert voices.delete("ann") is False
    print("  OK")


def test_consent_invariant():
    print("Testing the consent invariant...")
    voices.enroll("Bo", tone(3.0, 1200), consent_method="harvest-confirmed")
    vec = freq_embedder(tone(2.0, 1200))
    assert voices.match(vec)["name"] == "bo"
    # tamper: consent record removed from the store -> never dubbable again
    pdir = os.path.join(voices.voices_dir(), "bo")
    with open(os.path.join(pdir, "profile.json")) as f:
        prof = json.load(f)
    prof.pop("consent")
    with open(os.path.join(pdir, "profile.json"), "w") as f:
        json.dump(prof, f)
    assert voices.match(vec) is None
    try:
        voices.enroll("Eve", tone(2.0, 300), consent_method="")
        raise AssertionError("enrollment without consent must fail")
    except ValueError:
        pass
    voices.delete("bo")
    print("  OK")


def test_validation():
    print("Testing enrollment validation...")
    for bad in ("", "bad/name", "x" * 60, "ünïcödé"):
        try:
            voices.enroll(bad, tone(3.0, 300))
            raise AssertionError(f"name {bad!r} must be rejected")
        except ValueError:
            pass
    try:
        voices.enroll("tiny", tone(0.5, 300))
        raise AssertionError("0.5s clip must be rejected")
    except ValueError:
        pass
    print("  OK")


def test_path_traversal_guard():
    print("Testing profile path-traversal guard...")
    # DELETE /api/voices/.. used to rmtree the whole data dir — every name
    # that could address anything outside voices_dir/ must be inert
    assert voices._slug("..") == "" and voices._slug(".") == ""
    assert voices._slug("../evil") == "" and voices._slug("a/b") == ""
    assert voices._pdir("..") == "" and voices._pdir("ok name") != ""
    assert voices.delete("..") is False
    assert voices.delete(".") is False
    assert voices.delete("../../etc") is False
    assert voices.get("..") is None
    assert voices.set_allow_live("..", True) is None
    # and the data dir itself is still intact after all that
    assert os.path.isdir(os.path.dirname(voices.voices_dir()))
    print("  OK")


def test_sid_survives_deletion():
    print("Testing sid uniqueness across deletions...")
    a = voices.enroll("sid-a", tone(3.0, 900))
    voices.delete("sid-a")
    b = voices.enroll("sid-b", tone(3.0, 950))
    assert b["sid"] != a["sid"], "a deleted profile's sid must not be reused"
    voices.delete("sid-b")
    print("  OK")


# ------------------------------------------------------------------ server

def client():
    import server
    server.app.config["TESTING"] = True
    return server.app.test_client()


def test_server_voices_api():
    print("Testing /api/voices endpoints...")
    import server
    c = client()
    d = c.get("/api/voices").get_json()
    assert d["profiles"] == [] and d["embedder_available"] is True

    wav = wav_bytes(tone(3.0, 300))
    real_avail = voices.embedder_available
    voices.embedder_available = lambda: False
    try:
        r = c.post("/api/voices", data={"name": "ann", "consent": "true",
                                        "file": (io_wrap(wav), "a.wav")},
                   content_type="multipart/form-data")
        assert r.status_code == 409 and "embedder" in r.get_json()["error"]
    finally:
        voices.embedder_available = real_avail
    r = c.post("/api/voices", data={"name": "ann", "file": (io_wrap(wav), "a.wav")},
               content_type="multipart/form-data")
    assert r.status_code == 400 and "consent" in r.get_json()["error"].lower()
    r = c.post("/api/voices", data={"name": "ann", "consent": "true",
                                    "file": (io_wrap(wav), "a.wav")},
               content_type="multipart/form-data")
    assert r.status_code == 201, r.get_json()
    sid = r.get_json()["sid"]
    assert [p["name"] for p in c.get("/api/voices").get_json()["profiles"]] == ["ann"]

    r = c.post("/api/voices/ann", json={"allow_live": False})
    assert r.get_json()["allow_live"] is False
    assert c.post("/api/voices/nosuch", json={"allow_live": True}).status_code == 404
    assert c.delete("/api/voices/ann").status_code == 200
    assert c.delete("/api/voices/ann").status_code == 404

    # harvest from a finished meeting
    meetdir = os.path.join(_TMP, "meetings", "meeting-x")
    os.makedirs(meetdir, exist_ok=True)
    with open(os.path.join(meetdir, "audio.wav"), "wb") as f:
        f.write(wav_bytes(tone(8.0, 300)))
    real_out = server.OUTPUT_ROOT
    server.OUTPUT_ROOT = os.path.join(_TMP, "meetings")
    try:
        r = c.post("/api/voices/harvest", json={"name": "ann2", "dir": "meeting-x",
                                                "start": 1.0, "end": 5.0,
                                                "consent": True})
        assert r.status_code == 201, r.get_json()
        assert r.get_json()["consent"]["method"] == "harvest-confirmed"
        r = c.post("/api/voices/harvest", json={"name": "no", "dir": "meeting-x",
                                                "start": 1.0, "end": 5.0})
        assert r.status_code == 400                      # consent missing
        r = c.post("/api/voices/harvest", json={"name": "no", "dir": "../../etc",
                                                "start": 1.0, "end": 5.0,
                                                "consent": True})
        assert r.status_code == 404                      # path traversal blocked
    finally:
        server.OUTPUT_ROOT = real_out
        voices.delete("ann2")
    assert sid >= 1000
    print("  OK")


def io_wrap(b):
    import io
    return io.BytesIO(b)


def test_dubbing_uses_enrolled_voice():
    print("Testing dubbing speaker -> enrolled voice...")
    import server, tts

    class CapTTS(tts.FakeTTSBackend):
        def __init__(self):
            super().__init__()
            self.voices = []

        def synth(self, text, voice=None):
            self.voices.append(voice)
            return super().synth(text)

    voices.enroll("Ann", tone(3.0, 300))
    cap = CapTTS()
    real_tts, real_backend = server._TTS, server.TTS_BACKEND
    server._TTS, server.TTS_BACKEND = cap, "fake"
    try:
        server._reuse_session()
        server.session.status = "live"
        # dubbing is per-target now: enable it for Spanish specifically
        server.session.tts_targets = {"es"}
        server._sync_tts_enabled()
        sid = voices.list_profiles()[0]["sid"]

        server._match_speaker_voice(0, freq_embedder(tone(2.0, 300)))
        assert server.session.speaker_voices.get(0) == str(sid)
        server._match_speaker_voice(1, freq_embedder(tone(2.0, 900)))  # unknown
        assert 1 not in server.session.speaker_voices

        server._on_live_sentence("Hola a todos", {"start": 1.0, "speaker": 0}, "es")
        server._on_live_sentence("Hola otro", {"start": 2.0, "speaker": 1}, "es")
        # a sentence for a language nobody dubbed: nothing must be synthesized
        server._on_live_sentence("Bonjour", {"start": 3.0, "speaker": 0}, "fr")
        deadline = time.time() + 5
        while len(cap.voices) < 2 and time.time() < deadline:
            time.sleep(0.1)
        time.sleep(0.3)                      # give a wrong 'fr' dub time to show up
        assert len(cap.voices) == 2, cap.voices   # fr never reached the synth
        assert cap.voices[:2] == [str(sid), None], cap.voices
        # consent off -> a later match attempt binds nothing
        voices.set_allow_live("ann", False)
        server.session.speaker_voices.clear()
        server._match_speaker_voice(0, freq_embedder(tone(2.0, 300)))
        assert 0 not in server.session.speaker_voices
        server.session.tts_targets = set()
        server._sync_tts_enabled()
        server._reuse_session()
    finally:
        server._TTS, server.TTS_BACKEND = real_tts, real_backend
        voices.delete("ann")
    print("  OK")


if __name__ == "__main__":
    for fn in [test_enroll_list_match_delete, test_consent_invariant,
               test_validation, test_path_traversal_guard,
               test_sid_survives_deletion,
               test_server_voices_api,
               test_dubbing_uses_enrolled_voice]:
        fn()
    print("\nAll voice-profile tests passed.")
