#!/usr/bin/env python3
"""Unit tests for asr_engine text/device helpers.

join_text: the forced aligner emits one item per Chinese character; naive
" ".join wrote 就 是 这 into the transcript. join_text must glue CJK
boundaries without spaces and keep single spaces for latin words.
auto_device: must never require torch and must degrade to "cpu".

Run with: python tests/test_asr_join.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from asr_engine import join_text, auto_device, ASREngine


def test_join_text_cjk():
    print("Testing CJK-aware join...")
    assert join_text("就", "是") == "就是"
    assert join_text("就是", "这") == "就是这"
    assert join_text("的", "common") == "的common"        # CJK boundary wins
    assert join_text("common", "sense") == "common sense"
    assert join_text("好", "，") == "好，"                 # fullwidth punct
    assert join_text("，", "对") == "，对"
    assert join_text("done", "了") == "done了"
    assert join_text("", "x") == "x" and join_text("x", "") == "x"
    # full merge-loop shape: per-character aligner items
    out = ""
    for tok in ["就", "是", "这", "是", "common", "sense", "，", "好", "的"]:
        out = join_text(out, tok)
    assert out == "就是这是common sense，好的"
    print("  OK")


def test_auto_device():
    print("Testing device auto-resolution...")
    # must work with torch absent (CI) and never pick anything exotic
    assert auto_device("qwen") in ("cpu", "mps")
    assert auto_device("faster-whisper") == "cpu"
    eng = ASREngine(device="cpu")            # explicit always wins
    assert eng.device == "cpu"
    os.environ.pop("ASR_DEVICE", None)
    assert ASREngine().device in ("cpu", "mps")
    os.environ["ASR_DEVICE"] = "cuda"        # env override untouched
    assert ASREngine().device == "cuda"
    os.environ.pop("ASR_DEVICE", None)
    print("  OK")


if __name__ == "__main__":
    test_join_text_cjk()
    test_auto_device()
    print("\nAll asr_engine helper tests passed.")
