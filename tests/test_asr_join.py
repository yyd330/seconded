#!/usr/bin/env python3
"""Unit tests for asr_engine.join_text — CJK-aware fragment joining.

The forced aligner emits one item per Chinese character; naive " ".join
wrote 就 是 这 into the transcript. join_text must glue CJK boundaries
without spaces and keep single spaces for latin words. Run with:
python tests/test_asr_join.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from asr_engine import join_text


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


if __name__ == "__main__":
    test_join_text_cjk()
    print("\nAll join_text tests passed.")
