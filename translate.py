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

"""Live translation of transcript text via the local OpenAI-compatible backend.

Reuses summarize.py's backend plumbing (URL, model, transient-failure retries,
reasoning-model quirks) and language tables. Translation follows the summary
backend: point SUMMARY_API_URL / SUMMARY_MODEL (or the CLI flags) at any
OpenAI-compatible /v1/chat/completions endpoint and translation uses it too.
A dedicated translation/LLM slot can override it via SECONDED_LLM_URL /
SECONDED_LLM_MODEL (issue #3's per-slot Custom/Advanced mode).

Concurrency: local single-slot backends answer 429 when busy. A semaphore
caps in-flight translation requests (TRANSLATE_MAX_CONCURRENCY, default 2 —
room for one translation while a summary generation runs).
"""
import json
import logging
import os
import threading

import requests

import summarize as _s

log = logging.getLogger("translate")

# user-selectable target languages (id -> display name; ids are codes).
# The frontend shows its own localized labels; this map is the validation source.
TARGET_LANGUAGES = {
    "zh": "Simplified Chinese",
    "zh-TW": "Traditional Chinese",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "pt": "Portuguese",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "ru": "Russian",
    "ar": "Arabic",
    "hi": "Hindi",
    "th": "Thai",
    "vi": "Vietnamese",
    "id": "Indonesian",
    "tr": "Turkish",
    "pl": "Polish",
    "nl": "Dutch",
    "en": "English",
}

# code -> language name for the prompt (script variants included)
_LANG_NAMES = dict(_s.LANG_NAMES)
_LANG_NAMES["zh-TW"] = "Traditional Chinese (繁體中文)"

# reasoning models spend 10-30x the output size on hidden thinking; give
# translations a generous budget so `content` never arrives empty.
TRANSLATE_TIMEOUT = int(os.environ.get("TRANSLATE_TIMEOUT", "120"))
TRANSLATE_MAX_TOKENS = int(os.environ.get("TRANSLATE_MAX_TOKENS", "2048"))
TRANSLATE_MAX_CONCURRENCY = int(os.environ.get("TRANSLATE_MAX_CONCURRENCY", "2"))

_sem = threading.Semaphore(TRANSLATE_MAX_CONCURRENCY)
# Some backends reject the OpenAI-style `reasoning` param; remember the first
# rejection and stop sending it (saves 10-30x the tokens on reasoning models).
_send_reasoning_off = True
_reasoning_off_lock = threading.Lock()


def _no_thinking_extras() -> dict:
    """Request-body extras that turn hidden chain-of-thought off, phrased
    both ways: OpenAI-style `reasoning` (LM Studio) and llama.cpp's
    `chat_template_kwargs` (Qwen3 etc. ignore `reasoning`). Servers that
    validate unknown fields get a 400 and we stop sending both."""
    return {"reasoning": {"effort": "none"},
            "chat_template_kwargs": {"enable_thinking": False}}


def _rejected_reasoning(text: str) -> bool:
    t = (text or "").lower()
    return "reasoning" in t or "chat_template" in t

# ---------------------------------------------------------------- LLM slot
# The translation slot (issue #3 Custom/Advanced mode) may point at its own
# OpenAI-compatible server — e.g. a resident llama.cpp/llama-server kept warm
# for low-latency streaming — independently of the summary backend. Unset
# falls back to SUMMARY_API_URL / SUMMARY_MODEL (today's behavior).
LLM_URL = os.environ.get("SECONDED_LLM_URL") or None
LLM_MODEL = os.environ.get("SECONDED_LLM_MODEL") or None


def configure_llm(url: str = None, model: str = None):
    global LLM_URL, LLM_MODEL
    if url:
        LLM_URL = url
    if model:
        LLM_MODEL = model


def chat_endpoint():
    """(url, model) the translation slot actually talks to."""
    return (LLM_URL or _s.LMSTUDIO_URL, LLM_MODEL or _s.MODEL)


def is_available() -> bool:
    """A text backend is configured (translation slot, else summary backend)."""
    url, model = chat_endpoint()
    return bool(url and model)


def probe(timeout: float = 2.0):
    """Reachability check for the configured endpoint (used before enabling
    live translation, so the UI can refuse with an actionable message
    instead of a mystery 'connection error' mid-meeting).

    Returns None when the backend answers, else an error string."""
    url, _ = chat_endpoint()
    base = url.rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    try:
        r = requests.get(base + "/models", timeout=timeout)
        if r.status_code >= 500:
            return f"{base} answered HTTP {r.status_code}"
        return None
    except Exception as e:
        return f"cannot reach the LLM backend at {base} ({type(e).__name__})"


def _prompt(source: str, target_code: str) -> str:
    target = _LANG_NAMES.get(target_code, target_code)
    src_rule = ("Detect the language of the input yourself; always output "
                f"the translation in {target}." if source == "auto" else
                f"The input language is {source}; translate from it to {target}.")
    return (
        "You are a professional simultaneous interpreter translating a live "
        "meeting transcript chunk-by-chunk. The input is one chunk of speech, "
        "possibly mid-sentence.\n\n"
        f"{src_rule}\n"
        f"Write the translation in {target}.\n"
        "Rules:\n"
        "- Output ONLY the translation: no quotes, no prefixes, no explanations, no notes.\n"
        "- Translate everything, including fillers and interruptions; keep the tone natural and spoken.\n"
        "- Keep proper nouns, product names, technical terms and numbers in their original form.\n"
        "- If the input is empty, meaningless noise, or already entirely in the target language, "
        "output exactly: [no translation]"
    )


def translate(text: str, source: str = "auto", target: str = "en") -> "str | None":
    """Translate one transcript chunk. Raises on backend failure.

    source: language code or 'auto' (backend detects).
    target: a TARGET_LANGUAGES code.
    Returns the translated text ('' when the backend says there's nothing to
    translate) or None when the backend is busy (caller should skip this
    chunk rather than queue up behind a meeting summary).
    """
    text = (text or "").strip()
    if not text or target not in TARGET_LANGUAGES:
        return ""
    if not _sem.acquire(blocking=False):
        # never let live translation pile requests onto a busy local backend
        return None
    global _send_reasoning_off
    try:
        messages = [
            {"role": "system", "content": _prompt(source, target)},
            {"role": "user", "content": text},
        ]
        _url, model = chat_endpoint()
        base = {"model": model, "messages": messages,
                "max_tokens": TRANSLATE_MAX_TOKENS, "temperature": 0.2}
        try:
            if _send_reasoning_off:
                # OpenAI-style reasoning off: reasoning models spend 10-30x
                # the output size on hidden thinking (2 s vs 30 s per chunk).
                data = _post({**_no_thinking_extras(), **base})
            else:
                data = _post(dict(base))
        except _ReasoningParamRejected:
            with _reasoning_off_lock:
                _send_reasoning_off = False
            log.info("backend rejected the reasoning param; sending translations without it")
            data = _post(dict(base))
        out = _s._extract_text(data)
        if out.strip().lower().lstrip("[(").startswith("no translation"):
            return ""
        return out.strip()
    finally:
        _sem.release()


class _ReasoningParamRejected(Exception):
    pass


def _post(payload: dict) -> dict:
    """One chat completion on the translation slot; maps a 400 naming
    'reasoning' to a retry signal."""
    url, _model = chat_endpoint()
    try:
        r = requests.post(url, json=payload, timeout=TRANSLATE_TIMEOUT)
    except requests.exceptions.RequestException as e:
        raise RuntimeError(f"translation backend unreachable: {e}")
    if r.status_code == 400 and _rejected_reasoning(r.text):
        raise _ReasoningParamRejected()
    if r.status_code != 200:
        raise RuntimeError(f"translation backend returned {r.status_code}: "
                           f"{r.text[:200]}")
    return r.json()


def chat_stream(messages, on_token, max_tokens: int = None,
                temperature: float = 0.2, timeout: int = None) -> str:
    """Streaming chat completion on the LLM slot: calls on_token(text_delta)
    per decoded chunk as the model writes and returns the full text. Lets the
    live translator start speaking a sentence before the whole utterance is
    done (issue #3). Backends that ignore `stream` (plain JSON answer) are
    handled: the text arrives as one token.

    Raises RuntimeError on transport/HTTP errors (caller decides retries).
    """
    global _send_reasoning_off
    url, model = chat_endpoint()
    base = {"model": model, "messages": messages, "stream": True,
            "max_tokens": max_tokens or TRANSLATE_MAX_TOKENS,
            "temperature": temperature}

    def _open(payload):
        try:
            r = requests.post(url, json=payload, stream=True,
                              timeout=timeout or TRANSLATE_TIMEOUT)
        except requests.exceptions.RequestException as e:
            raise RuntimeError(f"translation backend unreachable: {e}")
        if r.status_code == 400 and _rejected_reasoning(r.text):
            r.close()          # don't strand the streamed connection on GC
            raise _ReasoningParamRejected()
        return r

    try:
        if _send_reasoning_off:
            r = _open({**_no_thinking_extras(), **base})
        else:
            r = _open(dict(base))
    except _ReasoningParamRejected:
        with _reasoning_off_lock:
            _send_reasoning_off = False
        log.info("backend rejected the reasoning param; streaming without it")
        try:
            r = _open(dict(base))
        except _ReasoningParamRejected as e:
            raise RuntimeError("translation backend returned 400 twice") from e
    with r:
        full = []

        def emit(piece: str):
            if piece:
                full.append(piece)
                on_token(piece)

        ctype = (r.headers.get("content-type") or "").lower()
        if "text/event-stream" not in ctype:
            # non-streaming backend: one JSON body
            if r.status_code != 200:
                raise RuntimeError(f"translation backend returned {r.status_code}: "
                                   f"{r.text[:200]}")
            emit(_s._extract_text(r.json()))
            return "".join(full)
        if r.status_code != 200:
            raise RuntimeError(f"translation backend returned {r.status_code}")
        # SSE spec mandates UTF-8, but llama.cpp-style servers omit the
        # charset and requests then falls back to ISO-8859-1 — which mangles
        # every non-ASCII translated sentence (Ã©-style mojibake)
        r.encoding = "utf-8"
        for raw in r.iter_lines(decode_unicode=True):
            if not raw or not raw.startswith("data:"):
                continue
            chunk = raw[5:].strip()
            if chunk == "[DONE]":
                break
            try:
                delta = json.loads(chunk)["choices"][0].get("delta", {})
            except (ValueError, KeyError, IndexError):
                continue
            emit(delta.get("content") or "")
        return "".join(full)
