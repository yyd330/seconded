#!/usr/bin/env python3
"""Unit tests for the multi-room features (no models, no ports): pause /
resume + the paused ingest cut, /start scenario presets, dubbing invariants
(dub needs an active target), multi-target /api/translate bookkeeping, the
/events language filter, and /api/share URL shapes.
Run with: python tests/test_rooms.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server

server.engine.load_final = lambda: None    # no models in unit tests
NO_SCEN = "/nonexistent-scenarios-dir"


def client():
    server.app.config["TESTING"] = True
    return server.app.test_client()


def _idle():
    server._reuse_session()
    server.session.status = "idle"


def _live(c):
    """Get the session to 'live' without any audio hardware: /start with the
    model-load stubbed, then wait for the boot thread to flip the status."""
    r = c.post("/start")
    assert r.status_code == 200, r.get_json()
    for _ in range(80):
        if server.session.status == "live":
            return
        time.sleep(0.05)
    raise AssertionError(f"never went live ({server.session.status})")


class _PushSpy:
    """Count frames that reach the ring buffer (the paused-cut assertion)."""

    def __init__(self):
        self.n = 0
        self._orig = server.session.push_arr

    def __enter__(self):
        server.session.push_arr = self._count
        return self

    def __exit__(self, *a):
        server.session.push_arr = self._orig

    def _count(self, arr):
        self.n += 1


def test_pause_resume_ingest_cut():
    print("Testing pause/resume + the paused ingest drop...")
    c = client()
    _idle()
    assert c.post("/pause").status_code == 409          # not live yet
    _live(c)
    assert c.post("/pause").get_json()["paused"] is True
    assert c.post("/pause").status_code == 200          # idempotent
    body = os.urandom(64)                                # 32 whole s16le samples
    with _PushSpy() as spy:
        r = c.post("/ingest", data=body, content_type="application/octet-stream")
        assert r.status_code == 204, r.status_code       # stream accepted…
        assert spy.n == 0                                # …but nothing recorded
        assert server.session.status == "live"           # pause ≠ stop
        r = c.post("/pause", json={})
        assert r.get_json()["paused"] is True
    assert c.post("/resume").get_json()["paused"] is False
    with _PushSpy() as spy:
        c.post("/ingest", data=body, content_type="application/octet-stream")
        assert spy.n == 1                                # recording again
    # the paused state is announced for caption screens
    events = [e["event"] for e in server.session.events]
    assert events.count("paused") >= 2
    _idle()
    print("  OK")


def test_start_scenario():
    print("Testing /start with a scenario preset...")
    c = client()
    _idle()
    r = c.post("/start", json={"scenario": "service"})
    assert r.status_code == 200, r.get_json()
    assert server.session.scenario == "service"
    assert server.session.summary_template == "sermon"
    # name prefill is the UI's job (it knows {date} live); the server never
    # invents a name on /start
    assert server.session.name is None
    # translation is NEVER auto-enabled by a scenario (deliberate click only)
    assert not server.session.trans_targets
    # the suggestion is visible for the UI's one-click chips
    st = c.get("/api/state").get_json()
    assert st["scenario"] == "service"
    assert st["translation"]["suggested"] == [{"source": "zh", "target": "en"}]
    c.post("/reset")
    assert server.session.scenario is None
    assert server.session.trans_suggested == []
    # summary settings intentionally survive reset; the scenario flag does not
    _idle()
    print("  OK")


def test_scenarios_api_and_views():
    print("Testing /api/scenarios + the audience view routes...")
    orig_dir = server._scenarios.scenarios_dir
    server._scenarios.scenarios_dir = lambda: NO_SCEN
    try:
        c = client()
        d = c.get("/api/scenarios").get_json()
        ids = [s["id"] for s in d["scenarios"]]
        assert ids == ["meeting", "service", "class", "interview"], ids
        assert all("defaults" in s and "icon" in s for s in d["scenarios"])
        for path in ("/welcome", "/captions", "/watch", "/session", "/"):
            r = c.get(path)
            assert r.status_code == 200, (path, r.status_code)
        assert b"captions.js" in c.get("/watch").data
        assert b"start.js" in c.get("/welcome").data
    finally:
        server._scenarios.scenarios_dir = orig_dir
    print("  OK")


def test_dubbing_invariants():
    print("Testing the dubbing ⇄ translation invariants...")
    c = client()
    _idle()
    orig_tts, orig_ensure = server._TTS, server._ensure_tts
    server._TTS = None
    server._ensure_tts = lambda force=False: True      # pretend sherpa is ready
    try:
        # dub needs an ACTIVE translation target: 409, never a silent maybe
        r = c.post("/api/tts", json={"enabled": True, "target": "en"})
        assert r.status_code == 409, r.get_json()
        with server.session.lock:
            server.session.trans_targets["en"] = {"source": "zh", "target": "en"}
        r = c.post("/api/tts", json={"enabled": True, "target": "en"})
        assert r.status_code == 200, r.get_json()
        assert server.session.tts_targets == {"en"}
        assert server.session.tts_enabled is True         # legacy flag in sync
        # dropping the language also stops dubbing it (and syncs the flag)
        r = c.post("/api/translate", json={"remove_target": "en"})
        assert r.status_code == 200
        assert server.session.tts_targets == set()
        assert server.session.tts_enabled is False
        assert "en" not in server.session.trans_targets
    finally:
        server._TTS, server._ensure_tts = orig_tts, orig_ensure
        _idle()
    print("  OK")


def test_multi_target_translate():
    print("Testing multi-target translation bookkeeping...")
    c = client()
    _idle()
    orig_avail = server._translate_mod.is_available
    orig_probe = server._translate_mod.probe
    server._translate_mod.is_available = lambda: True
    server._translate_mod.probe = lambda: None
    try:
        r = c.post("/api/translate", json={"enabled": True,
                                           "source": "zh", "target": "en"})
        assert r.status_code == 200, r.get_json()
        r = c.post("/api/translate", json={"enabled": True,
                                           "source": "zh", "target": "ko"})
        assert r.status_code == 200, r.get_json()
        g = c.get("/api/translate").get_json()
        assert sorted(g["dubbing"]) == []
        assert {a["target"] for a in g["active"]} == {"en", "ko"}
        assert g["config"]["target"] == "en"            # legacy primary
        # glossary-only POST is its own operation, not "turn everything off"
        r = c.post("/api/translate", json={"glossary": "_pastor: Pastor Wang_"})
        assert r.status_code == 200 and r.get_json().get("ok")
        assert server.session.glossary == "_pastor: Pastor Wang_"
        g = c.get("/api/translate").get_json()
        assert g["glossary"] == "_pastor: Pastor Wang_"
        assert {a["target"] for a in g["active"]} == {"en", "ko"}
        # remove one: the other survives
        c.post("/api/translate", json={"remove_target": "ko"})
        assert set(server.session.trans_targets) == {"en"}
        # full stop
        c.post("/api/translate", json={"enabled": False})
        assert set(server.session.trans_targets) == set()
        assert server.session.tts_enabled is False
    finally:
        server._translate_mod.is_available = orig_avail
        server._translate_mod.probe = orig_probe
        server.session.glossary = ""
        _idle()
    print("  OK")


def test_events_lang_filter():
    print("Testing the /events language filter…")
    f = server._event_for_langs
    assert f({"event": "status", "data": {}}, {"en"})
    assert f({"event": "utterance", "data": {}}, {"en"})
    assert f({"event": "translation", "data": {"target": "en"}}, {"en"})
    assert not f({"event": "translation", "data": {"target": "ko"}}, {"en"})
    assert not f({"event": "utterance_translated", "data": {"target": "ko"}}, {"en"})
    assert f({"event": "translation_off", "data": {"target": None}}, {"en"})
    assert f({"event": "translation", "data": {"target": "ko"}}, set())  # off
    assert f({"event": "tts_ready", "data": {"target": "ko"}}, {"ko", "en"})
    print("  OK")


def test_share_urls():
    print("Testing /api/share URL shapes...")
    c = client()
    orig_base, orig_tok = server._share_base, server.AUTH_TOKEN
    server._share_base = lambda: "http://192.168.1.10:8765"
    server.AUTH_TOKEN = "s3cret"
    try:
        with server.session.lock:
            server.session.trans_targets.clear()
            server.session.trans_targets["en"] = {"source": "zh", "target": "en"}
        hdr = {"X-Seconded-Token": "s3cret"}        # operator is already authed
        d = c.get("/api/share", headers=hdr).get_json()
        assert d["tokenized"] is True
        for entry in d["captions"] + d["watch"]:
            assert entry["url"].startswith("http://192.168.1.10:8765/")
            assert "token=s3cret" in entry["url"], entry["url"]
            assert "to=en" in entry["url"], entry["url"]
        assert any(e["url"].startswith("http://192.168.1.10:8765/watch?")
                   for e in d["watch"])
        assert "to=en" in d["captions"][0]["url"]
        # no active targets: audience can still join with the picker
        with server.session.lock:
            server.session.trans_targets.clear()
        d = c.get("/api/share", headers=hdr).get_json()
        assert d["watch"] and d["watch"][0]["lang"] is None
        assert "join=1" in d["watch"][0]["url"]
    finally:
        server._share_base, server.AUTH_TOKEN = orig_base, orig_tok
        _idle()
    print("  OK")


def test_qr_endpoint():
    print("Testing /api/qr (optional segno)...")
    c = client()
    r = c.get("/api/qr?text=" + "http://192.168.1.10:8765/watch?to=en&token=x")
    if r.status_code == 404:
        print("  (segno not installed — fallback shape checked)")
        assert "segno" in r.get_json()["error"]
    else:
        assert r.status_code == 200
        assert r.mimetype == "image/svg+xml"
        assert b"<svg" in r.data
    assert c.get("/api/qr").status_code == 400
    print("  OK")


if __name__ == "__main__":
    tests = [
        test_pause_resume_ingest_cut,
        test_start_scenario,
        test_scenarios_api_and_views,
        test_dubbing_invariants,
        test_multi_target_translate,
        test_events_lang_filter,
        test_share_urls,
        test_qr_endpoint,
    ]
    failed = 0
    for t in tests:
        try:
            t()
        except AssertionError as e:
            print(f"  FAIL: {e}")
            failed += 1
        except Exception as e:
            import traceback; traceback.print_exc()
            print(f"  ERROR: {e}")
            failed += 1
    print("\nAll tests passed" if failed == 0 else f"\n{failed} test(s) failed")
    sys.exit(1 if failed else 0)
