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

Concurrency: local single-slot backends answer 429 when busy. A semaphore
caps in-flight translation requests (TRANSLATE_MAX_CONCURRENCY, default 2 —
room for one translation while a summary generation runs).
"""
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


def is_available() -> bool:
    """A text backend is configured (translation reuses the summary backend)."""
    return bool(_s.LMSTUDIO_URL and _s.MODEL)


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
        base = {"model": _s.MODEL, "messages": messages,
                "max_tokens": TRANSLATE_MAX_TOKENS, "temperature": 0.2}
        try:
            if _send_reasoning_off:
                # OpenAI-style reasoning off: reasoning models spend 10-30x
                # the output size on hidden thinking (2 s vs 30 s per chunk).
                data = _post({"reasoning": {"effort": "none"}, **base})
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
    """One chat completion; maps a 400 naming 'reasoning' to a retry signal."""
    try:
        r = requests.post(_s.LMSTUDIO_URL, json=payload, timeout=TRANSLATE_TIMEOUT)
    except requests.exceptions.RequestException as e:
        raise RuntimeError(f"translation backend unreachable: {e}")
    if r.status_code == 400 and "reasoning" in r.text.lower():
        raise _ReasoningParamRejected()
    if r.status_code != 200:
        raise RuntimeError(f"translation backend returned {r.status_code}: "
                           f"{r.text[:200]}")
    return r.json()
