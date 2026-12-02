#!/usr/bin/env python3
"""Unit tests for server.py session lifecycle (no models, no ports).

Covers: summary settings surviving session reuse, /start + /reset, cancel
during model loading, upload/ingest guards, the regeneration lock, and the
worker generation guard. Run with: python tests/test_session.py
"""
import json
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server

# no models in the unit-test environment: boot()'s load must be instant
server.engine.load_final = lambda: None


def client():
    server.app.config["TESTING"] = True
    return server.app.test_client()


def _idle_session():
    server._reuse_session()
    server.session.status = "idle"


def test_summary_settings_survive_new_session():
    """Regression: /start and /reset must not drop the /api-settings-chosen
    template/length — the UI only pushes them on change, and uploads never."""
    print("Testing summary settings across session reuse...")
    c = client()
    _idle_session()
    c.post("/api/settings", json={"template": "executive", "length": "long"})
    assert server.session.summary_template == "executive"
    c.post("/start")
    time.sleep(0.1)                       # let boot() settle
    assert server.session.summary_template == "executive", "template lost on /start"
    assert server.session.summary_length == "long", "length lost on /start"
    c.post("/reset")
    assert server.session.summary_template == "executive", "template lost on /reset"
    assert server.session.summary_length == "long", "length lost on /reset"
    _idle_session()
    print("  OK")


def test_cancel_during_loading_is_final():
    """'Stop & discard' while the ASR model loads must land on idle — the
    session may not resurrect as live when loading finishes."""
    print("Testing cancel during model loading...")
    c = client()
    _idle_session()
    release = threading.Event()

    def slow_load():
        release.wait(timeout=10)

    orig_load = server.engine.load_final
    server.engine.load_final = slow_load
    try:
        r = c.post("/start")
        assert r.status_code == 200
        time.sleep(0.2)
        assert server.session.status == "loading"
        r = c.post("/cancel")
        assert r.status_code == 200
        release.set()
        for _ in range(50):
            if server.session.status != "loading":
                break
            time.sleep(0.1)
        assert server.session.status == "idle", \
            f"status after cancel = {server.session.status}"
    finally:
        server.engine.load_final = orig_load
        _idle_session()
    print("  OK")


def test_upload_rejected_while_loading():
    print("Testing upload rejected while loading...")
    c = client()
    _idle_session()
    server.session.status = "loading"
    try:
        r = c.post("/upload", data={})
        assert r.status_code == 409, f"upload accepted in state {server.session.status}"
    finally:
        _idle_session()
    print("  OK")


def test_ingest_rejects_odd_body():
    """A half sample must 400, not 500 the numpy conversion."""
    print("Testing ingest body validation...")
    c = client()
    _idle_session()
    server.session.status = "live"
    try:
        assert c.post("/ingest", data=b"\x01").status_code == 400
        assert c.post("/ingest", data=b"").status_code == 400
        assert c.post("/ingest", data=b"\x01\x02").status_code == 204
    finally:
        _idle_session()
    print("  OK")


def test_regenerate_lock_is_exclusive():
    print("Testing regeneration lock...")
    _idle_session()
    server.REGEN_LOCK.acquire(blocking=False)
    try:
        assert server._regenerate("/nonexistent") is False, \
            "second regeneration accepted while lock held"
    finally:
        server.REGEN_LOCK.release()
    print("  OK")


def test_stale_worker_cannot_touch_new_session():
    """A worker still transcribing when the session is replaced must drop
    its block, not append it to (or retire) the new session."""
    print("Testing worker generation guard...")
    _idle_session()
    session = server.session
    session.status = "live"
    session.push(b"\x00" * (2 * 50 * server.SR))   # 50 s of silence

    enter, proceed = threading.Event(), threading.Event()

    def fake_block(chunk, sr):
        enter.set()
        proceed.wait(timeout=10)
        return "en", "stale text", []

    orig_block, orig_backend = server._transcribe_block, server.engine._backend

    class FakeBackend:
        model = object()

    server._transcribe_block = fake_block
    server.engine._backend = FakeBackend()
    stale = session
    try:
        t = threading.Thread(target=server.worker_loop, daemon=True)
        t.start()
        assert enter.wait(timeout=5), "worker never reached transcribe"
        server._reuse_session()                    # session replaced mid-transcribe
        new = server.session
        proceed.set()
        t.join(timeout=10)
        assert not t.is_alive(), "stale worker did not stop"
        assert new.transcript_blocks == [], "stale block leaked into new session"
        assert new.blocks_done == 0, "stale worker advanced blocks_done"
    finally:
        server._transcribe_block = orig_block
        server.engine._backend = orig_backend
        _idle_session()
    print("  OK")


def test_finalizing_session_is_locked_down():
    """While a final pass is running, /start must not clobber the shared
    session; a history regeneration failure must not mark a healthy session
    as error."""
    print("Testing finalizing-session guards...")
    _idle_session()
    c = client()
    server.session.status = "finalizing"
    try:
        r = c.post("/start")
        assert r.status_code == 409, "start accepted mid-finalize"
    finally:
        _idle_session()

    # regen of some OTHER dir failing must leave a done session done
    server.session.status = "done"
    server.session.meeting_dir = None
    orig_summarize = server.summarize

    def boom(*a, **k):
        raise RuntimeError("simulated LLM failure")
    server.summarize = boom
    try:
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "transcript.txt"), "w") as f:
            f.write("[00:00:00.00] Speaker 1: hello\n")
        with open(os.path.join(d, "meta.json"), "w") as f:
            json.dump({"name": "x"}, f)
        assert server._regenerate(d) is True
        time.sleep(1.0)              # let the regen thread hit the failure
        assert server.session.status == "done", \
            "a foreign regen failure stomped the session status"
    finally:
        server.summarize = orig_summarize
        _idle_session()
    print("  OK")


if __name__ == "__main__":
    tests = [
        test_summary_settings_survive_new_session,
        test_cancel_during_loading_is_final,
        test_upload_rejected_while_loading,
        test_ingest_rejects_odd_body,
        test_regenerate_lock_is_exclusive,
        test_stale_worker_cannot_touch_new_session,
        test_finalizing_session_is_locked_down,
    ]
    failed = 0
    for t in tests:
        try:
            t()
        except AssertionError as e:
            print(f"  FAIL: {e}")
            failed += 1
        except Exception as e:
            print(f"  ERROR: {e}")
            failed += 1
    print("\nAll tests passed" if failed == 0 else f"\n{failed} test(s) failed")
    sys.exit(1 if failed else 0)
