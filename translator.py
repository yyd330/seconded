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

"""Resident streaming translator — issue #3 (phase 3 of the tier design).

Translates each live utterance (from the issue #2 pipeline) with the LLM slot
while the meeting runs, so translated text — and, via the on-sentence hook,
TTS — trails speech by seconds, not by the 45 s block cadence:

* **rolling context**: the last few source→target pairs travel with every
  request, keeping terminology, names and pronouns consistent across turns;
* **streaming decode**: sentences are split as tokens arrive (SentenceSplitter)
  so speech synthesis can start on the first sentence;
* one worker thread, one in-flight request — the gentlest possible load
  profile for a single-slot local backend; failures degrade by disabling
  translation instead of piling up requests.

The backend is any OpenAI-compatible endpoint chosen by translate.chat_endpoint
(SECONDED_LLM_URL, else SUMMARY_API_URL). `launch_llama_server` optionally
brings up a resident llama-server for a bundled GGUF (Custom/Advanced tier).
"""
import atexit
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from collections import deque

from asr_engine import join_text

log = logging.getLogger("translator")

_BREAKS = ".!?…。！？"
_MIN_SENT = 2          # "Oh." stays one sentence; stray "I" gets merged back
_HICKUP_CHARS = 160    # long un-punctuated run: cut at a word to unblock TTS
_CLOSE_CHARS = "\"'”’）)]} \t"


def ends_sentence(text: str) -> bool:
    """True when the utterance closes like a sentence (ignoring trailing
    quotes/brackets). Drives the UtteranceGrouper: complete sentences go to
    the translator immediately, fragments wait for their neighbours."""
    text = text.rstrip()
    while text and text[-1] in _CLOSE_CHARS:
        text = text[:-1].rstrip()
    return bool(text) and text[-1] in _BREAKS


class UtteranceGrouper:
    """Coalesces the live pipeline's micro-utterances into sentence-shaped
    units before they reach the translator (live-quality review, 2026-12-03):
    the VAD commits at every ~0.5 s pause, but "so the thing with the" →
    translated → dubbed alone is how live dubbing ends up talking nonsense.
    Whole sentences translate better, faster (fewer LLM round-trips) and
    sound far better spoken.

    feed(utt) merges into a pending group; the group is released when it
    ends in terminal punctuation, reaches max_chars, meets a different
    speaker, or goes quiet for max_gap seconds. stop() releases whatever is
    pending (end of meeting must not swallow the last sentence). sink(utt)
    receives one combined utterance dict (start/speaker of the first one)."""

    def __init__(self, sink, max_gap: float = 1.0, max_chars: int = 160):
        self.sink = sink
        self.max_gap = max_gap
        self.max_chars = max_chars
        self.released = 0          # groups emitted
        self.coalesced = 0         # utterances merged into those groups
        self._buf = []
        self._lock = threading.Lock()
        self._timer = None
        self._stopped = threading.Event()

    # -- producer side (pipeline thread) ------------------------------------
    def feed(self, utt: dict):
        if self._stopped.is_set() or not (utt.get("text") or "").strip():
            return
        out = None
        with self._lock:
            if self._buf:
                prev = self._buf[-1].get("speaker", -1)
                spk = utt.get("speaker", -1)
                if prev >= 0 and spk >= 0 and prev != spk:
                    out = self._release_locked()   # turn change: cut here
            self._buf.append(dict(utt))
            joined = self._text_locked()
            if ends_sentence(joined) or len(joined) >= self.max_chars:
                out = self._release_locked()
            else:
                self._arm_locked()
        if out:
            self.sink(out)

    def stop(self):
        """Release the pending group (once) and refuse further feeding."""
        if self._stopped.is_set():
            return
        self._stopped.set()
        with self._lock:
            out = self._release_locked()
        if out:
            self.sink(out)

    # -- internals ----------------------------------------------------------
    def _text_locked(self) -> str:
        return self._join(self._buf)

    def _arm_locked(self):
        if self._timer is not None:
            self._timer.cancel()
        self._timer = threading.Timer(self.max_gap, self._on_timer)
        self._timer.daemon = True
        self._timer.start()

    def _on_timer(self):
        if self._stopped.is_set():
            return
        out = None
        with self._lock:
            if self._buf:
                out = self._release_locked()
        if out:
            self.sink(out)

    def _release_locked(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self._buf:
            return None
        group, self._buf = self._buf, []
        first = group[0]
        out = {"start": first.get("start"), "end": group[-1].get("end"),
               "speaker": first.get("speaker", -1),
               "text": self._join(group)}
        if len(group) > 1:
            out["grouped"] = len(group)
        self.released += 1
        self.coalesced += len(group) - 1
        return out

    @staticmethod
    def _join(group):
        text = ""
        for u in group:
            text = join_text(text, u["text"].strip())
        return text


class SentenceSplitter:
    """Incremental sentence boundary detection over streamed tokens:
    feed(piece) returns the sentences completed by this piece; flush()
    returns the trailing fragment when decoding ends."""

    def __init__(self):
        self._buf = ""

    def feed(self, piece: str):
        out = []
        if piece:
            self._buf += piece
        while self._buf:
            i = min((self._buf.find(c) for c in _BREAKS if c in self._buf),
                    default=-1)
            nl = self._buf.find("\n")
            if nl >= 0 and (i < 0 or nl < i):
                i = nl
            if i < 0:
                break
            sent, self._buf = self._buf[:i + 1].strip(), self._buf[i + 1:].lstrip()
            if len(sent) >= _MIN_SENT:
                out.append(sent)
            else:
                self._buf = sent + " " + self._buf
        while len(self._buf) >= _HICKUP_CHARS:
            cut = self._buf.rfind(" ", 0, _HICKUP_CHARS)
            cut = cut if cut > 40 else _HICKUP_CHARS
            out.append(self._buf[:cut].strip())
            self._buf = self._buf[cut:].lstrip()
        return out

    def flush(self):
        s = self._buf.strip()
        self._buf = ""
        return s


class StreamingTranslator:
    """Queue worker translating live utterances with rolling context.
    callbacks: on_result(utt, text, sentences), on_sentence(sentence, utt)
    (fires during decode — the TTS lane hangs off this), on_status(msg).
    `chat(messages, emit_sentence) -> text` is injectable for tests; emit
    may be called per streamed sentence (optional for the fake)."""

    def __init__(self, source: str = "auto", target: str = "en",
                 on_result=None, on_sentence=None, on_status=None,
                 max_pairs: int = 5, max_failures: int = 5, chat=None,
                 glossary: str = None):
        if target == source:
            raise ValueError("translation target equals source language")
        self.source = source or "auto"
        self.target = target
        self.glossary = (glossary or "").strip()
        self.on_result, self.on_sentence, self.on_status = on_result, on_sentence, on_status
        self.context = deque(maxlen=max_pairs)     # [(source, translated)]
        self.max_failures = max_failures
        self._chat = chat or self._chat_backend
        self._q: queue.Queue = queue.Queue(maxsize=32)
        self._stopped = threading.Event()
        self._failures = 0
        self._lock = threading.Lock()
        self._lat = []
        self.stats = {"translated": 0, "failed": 0, "skipped_full": 0,
                      "sentences": 0, "loops": 0, "avg_latency": None}
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="stream-translator")
        self._thread.start()

    # ------------------------------------------------------------------ API
    def feed(self, utt: dict):
        if self._stopped.is_set() or not (utt.get("text") or "").strip():
            return
        try:
            self._q.put_nowait(utt)
        except queue.Full:
            self.stats["skipped_full"] += 1   # never queue behind a meeting

    def stop(self, timeout: float = 10.0):
        self._stopped.set()
        self._thread.join(timeout)

    def snapshot(self) -> dict:
        return {"target": self.target, "source": self.source,
                "running": not self._stopped.is_set(), **self.stats}

    # ------------------------------------------------------------- internals
    def _system(self) -> str:
        from translate import _LANG_NAMES
        tgt = _LANG_NAMES.get(self.target, self.target)
        src_rule = ("Detect the input language yourself." if self.source == "auto"
                    else f"The input language is {self.source}.")
        prompt = (
            "You are a professional simultaneous interpreter rendering a live "
            f"meeting transcript chunk by chunk. {src_rule}\n"
            f"Translate into {tgt}.\n"
            "Rules:\n"
            "- Output ONLY the translation: no quotes, prefixes, or notes.\n"
            "- Keep proper nouns, product names, technical terms and numbers.\n"
            "- The input comes from live speech recognition: it may contain "
            "the occasional recognition error — read it as spoken language, "
            "but never add, continue, or polish what the speaker did not say.\n"
            "- Your output will be SPOKEN ALOUD soon after: prefer short, "
            "plain sentences; never explain or comment.\n"
            "- If the input is meaningless noise or already entirely in the "
            "target language, output exactly: [no translation]"
        )
        if self.glossary:
            from summarize import glossary_rule
            prompt += "\n" + glossary_rule(self.glossary)
        return prompt

    def _user(self, text: str) -> str:
        if not self.context:
            return text
        mem = "\n".join(f"- {s} -> {t}" for s, t in self.context)
        return (f"Translation memory (recent turns, keep names and terms "
                f"consistent):\n{mem}\n\nTranslate the next utterance:\n{text}")

    def _messages(self, text: str):
        return [{"role": "system", "content": self._system()},
                {"role": "user", "content": self._user(text)}]

    def _chat_backend(self, messages, emit=None) -> str:
        """Default backend: streaming decode on the LLM slot; each completed
        sentence is delivered via emit(sentence) while decoding runs."""
        import translate as _t
        split = SentenceSplitter()
        emit = emit or (lambda s: None)
        # keep worst-case latency bounded: an utterance is short, so it never
        # needs the full TRANSLATE_MAX_TOKENS — a small model stuck in a
        # repetition loop could otherwise decode ~100 s into one block
        tl = len(messages[-1]["content"]) if messages else 0
        cap = max(64, min(_t.TRANSLATE_MAX_TOKENS, 48 + 2 * tl))

        def on_token(piece):
            for s in split.feed(piece):
                emit(s)
        full = _t.chat_stream(messages, on_token, max_tokens=cap)
        tail = split.flush()
        if tail:
            emit(tail)
        return full

    def _run(self):
        while True:
            try:
                utt = self._q.get(timeout=0.25)
            except queue.Empty:
                if self._stopped.is_set():
                    return
                continue
            if utt is None:
                return
            try:
                self._work(utt)
            except Exception as e:
                with self._lock:
                    self._failures += 1
                    failures = self._failures
                self.stats["failed"] += 1
                log.warning("live translation failed: %s", e)
                if self.on_status:
                    self.on_status(f"live translation error: {e}")
                if failures >= self.max_failures:
                    if self.on_status:
                        self.on_status("errors")
                    self._stopped.set()
                    return
                time.sleep(5)

    def _work(self, utt: dict):
        text = utt["text"].strip()
        sentences = []
        # Degeneration guard: small models occasionally fall into a
        # repetition loop — the same sentence again and again. Cutting the
        # stream at the SECOND occurrence keeps the dubbing from stuttering
        # (every emitted sentence is spoken!) and stops one broken block
        # from eating minutes of decode, instead of running to max_tokens.
        budget = 160 + 4 * len(text)          # chars we tolerate for one turn
        seen_norm = []
        used = [0]

        class _Degenerated(Exception):
            pass

        def emit(sentence):
            sentence = (sentence or "").strip()
            if not sentence:
                return
            norm = re.sub(r"[\W_]+", "", sentence.casefold())
            if norm and norm in seen_norm:
                raise _Degenerated(f"repeated sentence {sentence[:40]!r}")
            if used[0] > budget:
                raise _Degenerated("output budget exceeded")
            used[0] += len(sentence)
            if norm:
                seen_norm.append(norm)
            self.stats["sentences"] += 1
            sentences.append(sentence)
            if self.on_sentence:
                try:
                    self.on_sentence(sentence, utt)
                except Exception:
                    log.exception("on_sentence callback failed")

        t0 = time.time()
        degenerated = None
        try:
            out = (self._chat(self._messages(text), emit) or "").strip()
        except _Degenerated as d:
            degenerated = str(d)
            out = " ".join(sentences)
            self.stats["loops"] += 1
            log.warning("live translation degenerated (%s) on %r — stream cut",
                        d, text[:60])
            if self.on_status:
                self.on_status("repetition loop cut short")
        if out.lower().lstrip("[(").startswith("no translation"):
            out = ""
        with self._lock:
            self._failures = 0
        if not out:
            return
        if not sentences and not degenerated:
            # chat backend without streaming (tests, plain-JSON servers):
            # synthesize the sentence lane from the finished text
            sp = SentenceSplitter()
            try:
                for s in sp.feed(out):
                    emit(s)
                tail = sp.flush()
                if tail:
                    emit(tail)
            except _Degenerated as d:
                degenerated = str(d)
                out = " ".join(sentences)
                self.stats["loops"] += 1
        if self.context and self.context[-1][0] == text:
            self.context.pop()
        if not degenerated:
            # never teach the rolling memory what a loop looks like
            self.context.append((text, out))
        self.stats["translated"] += 1
        lat = time.time() - t0
        self._lat.append(lat)
        self.stats["avg_latency"] = round(sum(self._lat) / len(self._lat), 2)
        if self.on_result:
            self.on_result(utt, out, sentences)


# ------------------------------------------------------- resident llama-server

def llama_server_cmd(model_path: str, port: int = 8081,
                     model_name: str = "seconded-llm",
                     ctx: int = None, threads: int = None,
                     binary: str = None):
    """llama-server argv for the resident translation/summary slot.
    `binary` overrides the executable (managed install from llm_setup.py);
    default "llama-server" resolved via PATH.

    ctx defaults to 16384 (env SECONDED_LLM_CTX): reasoning models burn the
    window on hidden thinking, and 90-min meeting summaries need ~27 K tokens
    — 4-8 K produced truncated summaries and 400s (issue #6).
    -ngl 99 offloads all layers on Metal/CUDA builds; CPU builds ignore it."""
    ctx = int(ctx or os.environ.get("SECONDED_LLM_CTX") or 16384)
    cmd = [binary or "llama-server", "-m", os.path.expanduser(model_path),
           "--host", "127.0.0.1", "--port", str(port),
           "--ctx-size", str(ctx), "--alias", model_name,
           "-ngl", "99"]
    if threads:
        cmd += ["--threads", str(threads)]
    return cmd


def launch_llama_server(model_path: str, port: int = 8081,
                        model_name: str = "seconded-llm",
                        ready_timeout: int = 180,
                        binary: str = None):
    """Start a resident llama.cpp llama-server with a GGUF and wait until it
    answers. Returns (process, chat_completions_url). Terminates with this
    process (atexit). Uses `binary` when given (managed install), else the
    llama-server binary on PATH."""
    import requests
    binary = binary or shutil.which("llama-server")
    if not binary:
        raise RuntimeError("llama-server binary not found on PATH — install "
                           "llama.cpp, let Seconded auto-install the LLM slot "
                           "(default), or point SECONDED_LLM_URL at an "
                           "existing OpenAI-compatible server")
    path = os.path.expanduser(model_path)
    if not os.path.isfile(path):
        raise RuntimeError(f"GGUF model not found: {path}")
    log_dir = os.path.expanduser("~/.cache/seconded")
    os.makedirs(log_dir, exist_ok=True)
    logf = open(os.path.join(log_dir, f"llama-server-{port}.log"), "ab", buffering=0)
    try:
        proc = subprocess.Popen(llama_server_cmd(path, port, model_name,
                                                 binary=binary),
                                stdout=logf, stderr=logf)
    finally:
        # the child inherited its own handle; the parent must not keep the
        # file open — that locks it for its whole lifetime on Windows
        logf.close()
    atexit.register(lambda: proc.poll() is None and proc.terminate())
    deadline = time.time() + ready_timeout
    url = f"http://127.0.0.1:{port}/v1/chat/completions"
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"llama-server exited ({proc.returncode}); see {logf.name}")
        try:
            if requests.get(f"http://127.0.0.1:{port}/v1/models",
                            timeout=2).status_code == 200:
                log.info("resident llama-server ready on :%d", port)
                return proc, url
        except Exception:
            pass
        time.sleep(1.0)
    proc.terminate()
    raise RuntimeError(f"llama-server not ready within {ready_timeout}s; "
                       f"see {logf.name}")
