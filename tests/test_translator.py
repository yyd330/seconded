#!/usr/bin/env python3
"""Unit tests for translator.py / tts.py / translate.py slot plumbing (issue #3).

Covers: sentence splitting of streamed decode, rolling translation context,
failure cutoff, SSE streaming parse, LLM slot endpoint resolution, the TTS
backends and dispatch, and the server dubbing wiring (/api/tts + tts_ready).
No models, no network. Run with: python tests/test_translator.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import translate
import translator
import tts


# ------------------------------------------------------------------ splitter

def test_sentence_splitter():
    print("Testing sentence splitter...")
    sp = translator.SentenceSplitter()
    assert sp.feed("Hello ") == []
    assert sp.feed("there. Ho") == ["Hello there."]
    assert sp.feed("w are you? fine") == ["How are you?"]
    assert sp.flush() == "fine"
    zh = translator.SentenceSplitter()
    assert zh.feed("你好。接下") == ["你好。"]
    assert zh.flush() == "接下"
    # long un-punctuated runs cut at word boundaries to unblock TTS
    lg = translator.SentenceSplitter()
    out = lg.feed("word " * 60)
    assert out and all(len(s) <= translator._HICKUP_CHARS for s in out)
    print("  OK")


# ------------------------------------------------------------------ grouper

def test_utterance_grouper():
    print("Testing utterance grouper (no fragments to the translator)...")
    out = []
    g = translator.UtteranceGrouper(sink=out.append, max_gap=0.15)

    # complete sentences pass straight through
    g.feed({"text": "Hello there.", "start": 0.0, "speaker": 0})
    assert len(out) == 1 and out[0]["text"] == "Hello there.", out
    assert "grouped" not in out[0]

    # fragments coalesce until the sentence closes
    g.feed({"text": "so the thing", "start": 1.0, "speaker": 0})
    g.feed({"text": "with the widgets", "start": 1.4, "speaker": 0})
    assert len(out) == 1, out
    g.feed({"text": "ships tuesday.", "start": 1.8, "speaker": 0})
    assert len(out) == 2, out
    assert out[1]["text"] == "so the thing with the widgets ships tuesday."
    assert out[1]["start"] == 1.0 and out[1]["grouped"] == 3

    # CJK: no spaces at character boundaries
    g.feed({"text": "这个", "start": 3.0, "speaker": 0})
    g.feed({"text": "很好。", "start": 3.2, "speaker": 0})
    assert out[-1]["text"] == "这个很好。", out[-1]

    # speaker change cuts the group immediately
    g.feed({"text": "okay so", "start": 5.0, "speaker": 0})
    g.feed({"text": "right, and", "start": 5.1, "speaker": 1})
    assert len(out) == 4 and out[-1]["text"] == "okay so", out[-1]
    assert out[-1]["speaker"] == 0

    # silence releases a hanging fragment (max_gap); same-speaker
    # continuations merge first
    g.feed({"text": "hmm still talking", "start": 7.0, "speaker": 1})
    deadline = time.time() + 3
    while len(out) < 5 and time.time() < deadline:
        time.sleep(0.05)
    assert len(out) == 5 and out[-1]["text"] == "right, and hmm still talking", out[-1]
    assert out[-1]["speaker"] == 1
    g.feed({"text": "final thought", "start": 9.0, "speaker": 1})
    g.stop()
    assert out[-1]["text"] == "final thought", out[-1]
    g.feed({"text": "after stop.", "start": 9.5})    # swallowed after stop
    assert out[-1]["text"] == "final thought"
    assert g.released == 6 and g.coalesced >= 3, (g.released, g.coalesced)
    print("  OK")


def test_grouper_feeds_translator_sentences():
    print("Testing grouper -> translator pipeline...")
    prompts, results = [], []

    def fake_chat(messages, emit=None):
        prompts.append(messages[-1]["content"])
        out = "trad."
        if emit:
            emit(out)
        return out

    tr = translator.StreamingTranslator(
        target="de", chat=fake_chat,
        on_result=lambda utt, text, s: results.append(utt["text"]))
    g = translator.UtteranceGrouper(sink=tr.feed, max_gap=1.0)
    g.feed({"text": "when we", "start": 0.0, "speaker": 0})
    g.feed({"text": "merge these words.", "start": 0.3, "speaker": 0})
    deadline = time.time() + 5
    while not results and time.time() < deadline:
        time.sleep(0.05)
    assert results == ["when we merge these words."], results
    assert "merge these words." in prompts[0]
    g.stop()
    tr.stop()
    print("  OK")


# ------------------------------------------------------------------ translator

def test_streaming_translator_context_and_results():
    print("Testing streaming translator rolling context...")
    prompts, results, spoken = [], [], []

    def fake_chat(messages, emit=None):
        prompts.append(messages[1]["content"])
        out = f"trad {len(prompts)}"
        if emit:
            for part in out.split():
                emit(part + ".")           # simulate streaming sentences
        return out

    tr = translator.StreamingTranslator(
        target="es", chat=fake_chat,
        on_result=lambda utt, text, sents: results.append((utt["text"], text, list(sents))),
        on_sentence=lambda s, utt: spoken.append(s))
    for i in range(3):
        tr.feed({"text": f"utterance number {i}", "start": float(i)})
    deadline = time.time() + 10
    while len(results) < 3 and time.time() < deadline:
        time.sleep(0.05)
    tr.stop()
    assert len(results) == 3, results
    assert results[0][1] == "trad 1"
    # rolling context: turns 2 and 3 carry the previous pairs
    assert "trad 1" in prompts[1] and "utterance number 0" in prompts[1]
    assert "trad 2" in prompts[2]
    # first turn has no context preamble
    assert "Translation memory" not in prompts[0]
    assert spoken and spoken[0].endswith(".")
    st = tr.snapshot()
    assert st["translated"] == 3 and st["running"] is False
    print("  OK")


def test_translator_failure_cutoff():
    print("Testing translator failure cutoff...")
    statuses = []

    def boom(messages, emit=None):
        raise RuntimeError("backend down")

    tr = translator.StreamingTranslator(target="fr", chat=boom, max_failures=2,
                                        on_status=statuses.append)
    for i in range(6):
        tr.feed({"text": f"hello {i}", "start": float(i)})
    deadline = time.time() + 15
    while "errors" not in statuses and time.time() < deadline:
        time.sleep(0.05)
    tr.stop(timeout=2)
    assert "errors" in statuses, statuses
    assert tr.snapshot()["failed"] >= 2
    print("  OK")


def test_no_translation_marker():
    print("Testing [no translation] handling...")
    results = []
    tr = translator.StreamingTranslator(
        target="es", chat=lambda m, emit=None: "[no translation]",
        on_result=lambda u, t, s: results.append(t))
    tr.feed({"text": "noise noise", "start": 0.0})
    time.sleep(1.0)
    tr.stop()
    assert results == [], results
    assert tr.snapshot()["translated"] == 0
    print("  OK")


# ------------------------------------------------------------------ slots

def test_llm_slot_resolution():
    print("Testing LLM slot endpoint resolution...")
    import summarize
    u0, m0 = translate.LLM_URL, translate.LLM_MODEL
    try:
        translate.LLM_URL = translate.LLM_MODEL = None
        assert translate.chat_endpoint() == (summarize.LMSTUDIO_URL,
                                             summarize.MODEL)
        translate.configure_llm(url="http://box:8081/v1/chat/completions",
                                model="seconded-llm")
        assert translate.chat_endpoint() == ("http://box:8081/v1/chat/completions",
                                             "seconded-llm")
    finally:
        translate.LLM_URL, translate.LLM_MODEL = u0, m0
    print("  OK")


class _FakeResp:
    status_code = 200
    headers = {"content-type": "text/event-stream"}
    text = ""

    def __init__(self, lines):
        self.lines = lines

    def iter_lines(self, decode_unicode=True):
        return iter(self.lines)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_chat_stream_parses_sse():
    print("Testing chat_stream SSE parsing...")
    real = translate.requests

    class FakeRequests:
        RequestException = Exception

        def __init__(self):
            self.payloads = []

        def post(self, url, json=None, stream=None, timeout=None):
            self.payloads.append(json)
            return _FakeResp([
                'data: {"choices":[{"delta":{"content":"Bu"}}]}',
                "event-soup that must be ignored",
                'data: {"choices":[{"delta":{"content":"eno."}}]}',
                "data: [DONE]"])

    fake = FakeRequests()
    try:
        translate.requests = fake
        got = []
        full = translate.chat_stream([{"role": "user", "content": "x"}],
                                     got.append)
        assert full == "Bueno." and got == ["Bu", "eno."], (full, got)
        assert fake.payloads[0]["stream"] is True
    finally:
        translate.requests = real
    print("  OK")


def test_llama_server_cmd():
    print("Testing llama-server command builder...")
    cmd = translator.llama_server_cmd("~/models/m.gguf", port=9090,
                                      model_name="slot", ctx=4096, threads=4)
    assert cmd[0] == "llama-server" and "-m" in cmd
    assert "9090" in cmd and "4096" in cmd and "slot" in cmd
    assert cmd[cmd.index("-m") + 1].startswith(os.path.expanduser("~"))
    # managed installs (llm_setup.py) pass the binary explicitly
    cmd = translator.llama_server_cmd("m.gguf",
                                      binary="/c/llama/b1/llama-server")
    assert cmd[0] == "/c/llama/b1/llama-server"
    print("  OK")


# ------------------------------------------------------------------ TTS

def test_fake_tts_backend():
    print("Testing fake TTS backend...")
    b = tts.FakeTTSBackend()
    wav = b.synth("hello world, this is a test")
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    import io as _io
    import soundfile as sf
    d, sr = sf.read(_io.BytesIO(wav))
    assert sr == 16000 and 0.1 <= len(d) / sr <= 2.4
    assert b.calls == ["hello world, this is a test"]
    try:
        b.synth("   ")
        raise AssertionError("empty text must raise")
    except ValueError:
        pass
    print("  OK")


def test_tts_chunking():
    print("Testing dub-lane sentence chunking...")
    import server
    assert server._tts_chunks("corta frase.") == ["corta frase."]
    long_s = ("Aquí hay una comparación, uno es carnal, otro es espiritual, "
              "y esto enfatiza dos señores, dos sistemas, dos departamentos, "
              "¿qué significa todo esto en la práctica diaria?")
    parts = server._tts_chunks(long_s)
    assert len(parts) >= 3 and "".join(parts).replace(" ", "") == \
        long_s.replace(" ", "")
    assert all(len(p) <= 60 for p in parts)
    # no punctuation at all: still chunks instead of blocking on one call
    words = ("word " * 40).strip()
    assert all(len(p) <= 60 for p in server._tts_chunks(words))
    print("  OK")


def test_tts_dispatch():
    print("Testing TTS backend dispatch...")
    assert tts.create_backend("off") is None
    assert tts.create_backend("") is None
    assert isinstance(tts.create_backend("fake"), tts.FakeTTSBackend)
    assert isinstance(tts.create_backend("auto"), tts.SherpaTTSBackend)
    assert isinstance(tts.available("auto"), bool)   # sherpa present or not
    assert tts.available("fake") is True
    assert tts.available("off") is False
    try:
        tts.create_backend("bogus")
        raise AssertionError("unknown kind must raise")
    except ValueError:
        pass
    print("  OK")


# ------------------------------------------------------------------ server

def test_server_dubbing_wiring():
    print("Testing server dubbing wiring...")
    import server
    server.app.config["TESTING"] = True
    server.engine.load_final = lambda: None
    c = server.app.test_client()

    server._reuse_session()
    server.TTS_BACKEND = "off"
    r = c.get("/api/tts")
    assert r.status_code == 200 and r.get_json()["enabled"] is False
    r = c.post("/api/tts", json={"enabled": True})
    assert r.status_code == 409, "enabling without backend must be 409"

    server.TTS_BACKEND = "fake"
    assert server._ensure_tts() is not None
    # new invariant: dubbing needs an ACTIVE translation language — enabling
    # voice alone is meaningless when no target produces sentences to speak
    r = c.post("/api/tts", json={"enabled": True})
    assert r.status_code == 409, "dubbing without an active language must be 409"
    with server.session.lock:   # the unit env has no LLM to POST /api/translate to
        server.session.trans_targets["fr"] = {"source": "auto", "target": "fr"}
    r = c.post("/api/tts", json={"enabled": True, "target": "fr"})
    assert r.get_json()["enabled"] is True
    assert "fake" in r.get_json()["backend"]

    # a translated sentence flows to the dubbing pump -> file + SSE event
    server.session.status = "live"
    before = len(server._TTS_FILES)
    server._on_live_sentence("Bonjour tout le monde", {"start": 1.5, "speaker": 0}, "fr")
    deadline = time.time() + 5
    while len(server._TTS_FILES) <= before and time.time() < deadline:
        time.sleep(0.1)
    assert len(server._TTS_FILES) == before + 1, "dubbing clip not produced"
    name = list(server._TTS_FILES)[-1]     # insertion order: newest last
    r = c.get(f"/api/tts/{name}")
    assert r.status_code == 200 and r.mimetype == "audio/wav"
    assert c.get("/api/tts/utt999999.wav").status_code == 404
    evts = [e for e in server.session.events if e["event"] == "tts_ready"]
    assert evts and evts[-1]["data"]["url"].endswith(name)
    assert evts[-1]["data"]["target"] == "fr"
    # a language without dubbing never speaks
    server._on_live_sentence("Bonjour l'ami", {"start": 9.0, "speaker": 0}, "ko")
    time.sleep(0.6)
    assert len(server._TTS_FILES) == before + 1, "un-dubbed language produced audio"

    # translation off stops the streaming translator cleanly (request thread)
    c.post("/api/translate", json={"enabled": False})
    assert c.get("/api/translate").get_json()["streaming"] is None
    assert not server.session.tts_targets, "translation off must drop dubbing"

    # TTS failure latch: broken config fails once, isn't retried per sentence
    server.TTS_BACKEND = "http"            # load() fails: no URL configured
    server._TTS = None                     # drop the fake backend from above
    os.environ.pop("SECONDED_TTS_URL", None)
    assert server._ensure_tts() is None
    assert server._TTS_FAILED is True
    assert server._ensure_tts() is None    # latched (no retry storm)
    assert server._ensure_tts(force=True) is None   # explicit retry allowed
    server.TTS_BACKEND = "off"
    server._TTS, server._TTS_FAILED = None, False

    r = c.post("/api/tts", json={"enabled": False})
    assert r.get_json()["enabled"] is False
    server.TTS_BACKEND = "off"
    server._reuse_session()
    print("  OK")


def test_probe_actionable_errors():
    """Enabling translation against a dead backend must produce an error the
    user can act on (this was the 'connection error' mid-meeting complaint)."""
    print("Testing translation backend probe...")
    import translate as T
    url, model = T.LLM_URL, T.LLM_MODEL
    try:
        T.configure_llm(url="http://127.0.0.1:9/v1/chat/completions", model="m")
        err = T.probe(timeout=0.3)
        assert err and "cannot reach" in err and "127.0.0.1:9" in err, err

        calls = {}

        class Resp:
            status_code = 200

        class FakeRequests:
            @staticmethod
            def get(u, timeout):
                calls["url"] = u
                return Resp()

        orig = T.requests
        T.requests = FakeRequests
        try:
            assert T.probe() is None
            assert calls["url"] == "http://127.0.0.1:9/v1/models"
            Resp.status_code = 503
            assert "HTTP 503" in T.probe()
        finally:
            T.requests = orig
    finally:
        T.configure_llm(url=url, model=model)
    print("  OK")


def test_translator_loop_cutoff():
    """A degenerated backend (same sentence forever, like a small model in a
    repetition loop) is cut at the repeat: dubbing hears the sentence ONCE
    and the transcript block stays short instead of a wall of repeats."""
    print("Testing translator repetition-loop cutoff...")
    spoken, results = [], []

    def loopchat(messages, emit=None):
        for _ in range(500):
            emit("Buenas noches a todos.")
        return "Buenas noches a todos. " * 500

    tr = translator.StreamingTranslator(
        target="es", chat=loopchat,
        on_result=lambda utt, text, s: results.append(text),
        on_sentence=lambda s, utt: spoken.append(s))
    tr.feed({"text": "Good evening everyone", "start": 0.0})
    deadline = time.time() + 5
    while not results and time.time() < deadline:
        time.sleep(0.05)
    tr.stop()
    assert results == ["Buenas noches a todos."], results
    assert spoken == ["Buenas noches a todos."]   # dubbing never stutters
    assert tr.snapshot()["loops"] == 1
    print("  OK")


def test_translator_output_budget():
    """A runaway backend that never repeats is still cut at the char budget
    — one block can never balloon into 'a million repeated words'."""
    print("Testing translator output budget...")
    results, spoken = [], []

    def ramble(messages, emit=None):
        out = []
        for i in range(2000):
            s = f"unique sentence number {i} goes on and on and on. "
            out.append(s)
            emit(s.strip())
        return "".join(out)

    tr = translator.StreamingTranslator(
        target="es", chat=ramble,
        on_result=lambda utt, text, s: results.append(text),
        on_sentence=lambda s, utt: spoken.append(s))
    tr.feed({"text": "short one", "start": 0.0})
    deadline = time.time() + 5
    while not results and time.time() < deadline:
        time.sleep(0.05)
    tr.stop()
    assert results and len(results[0]) < 500, len(results[0])
    assert tr.snapshot()["loops"] == 1
    print("  OK")


if __name__ == "__main__":
    for fn in [test_sentence_splitter, test_utterance_grouper,
               test_grouper_feeds_translator_sentences,
               test_streaming_translator_context_and_results,
               test_translator_failure_cutoff, test_no_translation_marker,
               test_llm_slot_resolution, test_chat_stream_parses_sse,
               test_llama_server_cmd, test_fake_tts_backend, test_tts_dispatch,
               test_tts_chunking,
               test_server_dubbing_wiring, test_probe_actionable_errors,
               test_translator_loop_cutoff, test_translator_output_budget]:
        fn()
    print("\nAll translator/TTS tests passed.")
