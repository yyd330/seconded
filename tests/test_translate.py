#!/usr/bin/env python3
"""Unit tests for translate.py (live translation).

Runs WITHOUT a backend: request plumbing is monkeypatched.
Run with: .venv/bin/python -m pytest tests/test_translate.py -q
"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import translate


def _ok(content):
    # translate._post returns the parsed JSON dict (r.json()), not a response
    return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}


def test_prompt_auto_vs_explicit_source():
    p_auto = translate._prompt("auto", "zh")
    assert "Detect the language" in p_auto and "Simplified Chinese" in p_auto
    p_exp = translate._prompt("en", "es")
    assert "input language is en" in p_exp and "Spanish" in p_exp
    assert "Traditional Chinese" in translate._prompt("auto", "zh-TW")


def test_unsupported_target_returns_empty():
    assert translate.translate("hello", target="klingon") == ""
    # supported target: must actually call the backend (stubbed — tests run
    # with no backend) rather than short-circuit to ""
    orig = translate._post
    translate._post = lambda p: _ok("hola")
    try:
        assert translate.translate("hello", target="es") == "hola"
    finally:
        translate._post = orig


def test_empty_text_skips_backend():
    called = []
    orig = translate._post
    translate._post = lambda p: called.append(p) or _ok("x")
    try:
        assert translate.translate("   ", target="zh") == ""
        assert not called
    finally:
        translate._post = orig


def test_translates_and_validates_payload():
    seen = {}
    def fake_post(payload):
        seen.update(payload)
        return _ok("你好")
    orig = translate._post
    translate._post = fake_post
    try:
        out = translate.translate("hello", source="en", target="zh")
        assert out == "你好"
        # tokens are scaled to the input (loop-damage bound) and capped:
        assert seen["max_tokens"] == 96          # 5-char input -> minimal budget
        assert any(m["role"] == "system" and "interpreter" in m["content"]
                   for m in seen["messages"])
        assert seen["messages"][-1]["content"] == "hello"
        translate.translate("x" * 2000, source="en", target="zh")
        assert seen["max_tokens"] == 2048        # long input -> full TRANSLATE_MAX_TOKENS
    finally:
        translate._post = orig


def test_no_translation_marker_becomes_empty():
    orig = translate._post
    translate._post = lambda p: _ok("[no translation]")
    try:
        assert translate.translate("bonjour", source="fr", target="fr") == ""
    finally:
        translate._post = orig


def test_busy_backend_returns_none():
    # drain the semaphore: translate must give up immediately, not queue
    held = 0
    while translate._sem.acquire(blocking=False):
        held += 1
    try:
        assert translate.translate("hello", target="zh") is None
    finally:
        for _ in range(held):
            translate._sem.release()


def test_reasoning_param_fallback():
    """A backend that 400s on the reasoning param is remembered and the
    request retried without it."""
    calls = []
    def fake_post(payload):
        calls.append("reasoning" in payload)
        if calls[-1]:
            raise translate._ReasoningParamRejected()
        return _ok("ok")
    orig_post, orig_flag = translate._post, translate._send_reasoning_off
    translate._send_reasoning_off = True
    try:
        translate._post = fake_post
        assert translate.translate("hello", target="zh") == "ok"
        assert calls == [True, False]          # rejected, retried without param
        assert translate._send_reasoning_off is False
    finally:
        translate._post = orig_post
        translate._send_reasoning_off = orig_flag


def test_backend_error_status_raises():
    orig = translate._post
    def boom(payload):
        raise RuntimeError("translation backend returned 500: nope")
    translate._post = boom
    try:
        try:
            translate.translate("hello", target="zh")
            assert False, "should raise"
        except RuntimeError as e:
            assert "500" in str(e)
    finally:
        translate._post = orig


def test_target_languages_table():
    for code in ("zh", "zh-TW", "es", "en", "fr", "ja"):
        assert code in translate.TARGET_LANGUAGES
    assert translate.TARGET_LANGUAGES["zh-TW"].startswith("Traditional")


def test_thinking_param_demotion():
    """A 400 naming ONE thinking-off param drops only that variant. Dropping
    both at once silently re-enables thinking — the slow, repetition-prone
    mode behind 'translations are slow and full of repeated words'."""
    orig = (translate._thinking_mode, translate._send_reasoning_off)
    try:
        translate._thinking_mode, translate._send_reasoning_off = "both", True
        assert translate._demote_thinking('unknown key: chat_template_kwargs')
        assert translate._thinking_mode == "reasoning"
        assert translate._no_thinking_extras() == {"reasoning": {"effort": "none"}}
        assert translate._demote_thinking('unknown key: reasoning')
        assert translate._thinking_mode == "template"
        assert translate._no_thinking_extras() == {
            "chat_template_kwargs": {"enable_thinking": False}}
        assert translate._demote_thinking("bad request") is False
        assert translate._thinking_mode == "none"
    finally:
        translate._thinking_mode, translate._send_reasoning_off = orig


def test_partial_thinking_rejection_keeps_other_variant():
    """Backend rejects chat_template_kwargs only -> the retry still sends
    `reasoning` (not a naked thinking-on request)."""
    calls = []

    def fake_post(payload):
        calls.append(payload)
        if "chat_template_kwargs" in payload:
            raise translate._ReasoningParamRejected("unknown key chat_template_kwargs")
        return _ok("hola")

    orig_post = translate._post
    orig = (translate._thinking_mode, translate._send_reasoning_off)
    translate._post = fake_post
    translate._thinking_mode, translate._send_reasoning_off = "both", True
    try:
        assert translate.translate("hello", target="es") == "hola"
        assert len(calls) == 2
        assert "reasoning" in calls[1] and "chat_template_kwargs" not in calls[1]
        assert translate._thinking_mode == "reasoning"
    finally:
        translate._post = orig_post
        translate._thinking_mode, translate._send_reasoning_off = orig


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
