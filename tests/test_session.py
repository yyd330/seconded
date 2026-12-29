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
from types import SimpleNamespace
from unittest.mock import Mock, patch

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


def test_final_pass_preserves_blocks_with_missing_or_partial_timestamps():
    """Only the incomplete blocks should lose word timing, never words."""
    session = server.Session()
    session.load_audio(server.np.zeros(32 * server.SR))
    session.blocks_done = 20 * server.SR
    session.transcript_blocks = [
        {"start": 0, "lang": "en", "text": "Hi", "items": []},
        {"start": 10, "lang": "en", "text": "We should meet on Friday",
         "items": [(11, 12, "We"), (12, 13, "should"), (13, 14, "meet")]},
    ]
    engine = Mock(model=object(), description="test")
    engine.transcribe_with_timestamps.return_value = ("en", "Keep timing", [
        SimpleNamespace(start_time=1, end_time=2, text="Keep"),
        SimpleNamespace(start_time=10, end_time=11, text="timing"),
    ])
    summarize = Mock(return_value="Test summary")
    final = []
    finished = threading.Event()

    def broadcast(event, data):
        if event == "final":
            final.extend(data["segments"])
        if session.status in ("done", "error"):
            finished.set()

    with tempfile.TemporaryDirectory() as root, patch.multiple(
            server, session=session, engine=engine, OUTPUT_ROOT=root,
            diarize=Mock(return_value=[]), summarize=summarize, sse_broadcast=broadcast):
        server._final_pass_body()
        assert finished.wait(5) and session.status == "done"
        assert [(s["start"], s["end"], s["text"]) for s in final] == [
            (0, 10, "Hi"), (10, 20, "We should meet on Friday"),
            (21, 22, "Keep"), (30, 31, "timing"),
        ]
        with open(os.path.join(session.meeting_dir, "meta.json")) as f:
            assert json.load(f)["segments"] == final
        with open(os.path.join(session.meeting_dir, "transcript.txt")) as f:
            transcript = f.read().strip()
        assert "We should meet on Friday" in transcript
        assert summarize.call_args.args[0] == transcript
        with open(os.path.join(session.meeting_dir, "transcript.vtt")) as f:
            assert "We should meet on Friday" in f.read()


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


def test_lock_and_events_survive_reuse():
    """_reuse_session() re-inits the session in place; background threads may
    still hold references, so lock + abort/worker events are reused and
    cleared — never swapped underneath a running worker."""
    print("Testing session object identity across reuse...")
    server._reuse_session()
    lk, ab, wd = server.session.lock, server.session.abort_event, server.session.worker_done
    assert wd.is_set()
    ab.set()
    server._reuse_session()
    assert server.session.lock is lk, "lock was replaced"
    assert server.session.abort_event is ab, "abort_event was replaced"
    assert not server.session.abort_event.is_set(), "abort_event must be cleared, not replaced"
    assert server.session.worker_done is wd and wd.is_set()
    print("  OK")


def test_write_json_concurrent_writers():
    """A fixed ".tmp" name let two writers of the same meta.json corrupt each
    other; unique temps + rename must survive concurrency."""
    print("Testing _write_json concurrent writers...")
    d = tempfile.mkdtemp()
    path = os.path.join(d, "meta.json")
    errs = []

    def w(i):
        try:
            for _ in range(30):
                server._write_json(path, {"i": i, "pad": "x" * (i * 37)})
        except Exception as e:
            errs.append(e)

    ths = [threading.Thread(target=w, args=(i,)) for i in range(8)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert not errs, f"writer raised: {errs[0]!r}"
    with open(path) as f:
        obj = json.load(f)
    assert set(obj) == {"i", "pad"}, obj
    left = [f for f in os.listdir(d) if f.endswith(".tmp")]
    assert not left, f"temp files left behind: {left}"
    print("  OK")


def test_https_cert_never_fatal():
    """--https-port with neither mkcert nor openssl (the stock-Windows case):
    the fallback is the pure-Python self-signed cert (cryptography) or a
    graceful None → HTTP-only. It may never raise — the old SystemExit meant
    the whole server refused to boot over a certificate."""
    print("Testing HTTPS cert fallback (no external binaries)...")
    orig_dir, orig_ip = server.CERT_DIR, server._lan_ip
    orig_which = server.shutil.which
    d = tempfile.mkdtemp()
    try:
        server.CERT_DIR = d
        server._lan_ip = lambda: "10.9.8.7"
        server.shutil.which = lambda name: None      # no mkcert, no openssl
        result = server._https_cert()
        try:
            import cryptography  # noqa: F401
            have_crypto = True
        except ImportError:
            have_crypto = False
        if have_crypto:
            assert isinstance(result, tuple), "expected (crt, key) with cryptography"
            crt, key = result
            assert os.path.exists(crt) and os.path.exists(key)
            assert server._cert_covers(crt, "10.9.8.7"), "cert SAN must include the LAN IP"
            assert not server._cert_covers(crt, "10.0.0.99"), "stale IP must not verify"
        else:
            assert result is None, "no cryptography → None (HTTP-only), never an exception"
        assert server._https_cert() == result, "second call must reuse the existing cert"
    finally:
        server.CERT_DIR, server._lan_ip, server.shutil.which = orig_dir, orig_ip, orig_which
    print("  OK")


if __name__ == "__main__":
    tests = [
        test_summary_settings_survive_new_session,
        test_cancel_during_loading_is_final,
        test_upload_rejected_while_loading,
        test_ingest_rejects_odd_body,
        test_regenerate_lock_is_exclusive,
        test_stale_worker_cannot_touch_new_session,
        test_final_pass_preserves_blocks_with_missing_or_partial_timestamps,
        test_finalizing_session_is_locked_down,
        test_lock_and_events_survive_reuse,
        test_write_json_concurrent_writers,
        test_https_cert_never_fatal,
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
