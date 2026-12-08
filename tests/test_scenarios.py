#!/usr/bin/env python3
"""Unit tests for scenarios.py — scenario presets + the sermon template and
glossary plumbing they rely on (no models). Run with: python tests/test_scenarios.py"""
import json
import os
import sys
import tempfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scenarios

MISSING = "/nonexistent-scenarios-dir"


def test_built_ins():
    print("Testing built-in scenarios...")
    out = scenarios.all_scenarios(dir_override=MISSING)
    ids = [s["id"] for s in out]
    assert ids == ["meeting", "service", "class", "interview"], ids
    svc = scenarios.get("service", dir_override=MISSING)
    d = svc["defaults"]
    assert d["template"] == "sermon" and d["default_view"] == "captions"
    assert d["trans"] == [{"source": "zh", "target": "en"}], d["trans"]
    assert "{date}" in d["name_pattern"]
    assert scenarios.get("clinic", dir_override=MISSING) is None
    print("  OK")


def test_user_files():
    print("Testing user scenario files (override, extend, skip broken)...")
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "meeting.json"), "w") as f:
            json.dump({"label_en": "Meeting night", "icon": "🔥",
                       "defaults": {"template": "detailed"}}, f)
        with open(os.path.join(d, "clinic.json"), "w") as f:
            json.dump({"label_en": "Clinic", "defaults":
                       {"trans": [{"source": "auto", "target": "en"},
                                  {"source": "xx", "target": "yy"}]}}, f)
        with open(os.path.join(d, "broken.json"), "w") as f:
            f.write("{not json")
        out = scenarios.all_scenarios(dir_override=d)
        by_id = {s["id"]: s for s in out}
        assert by_id["meeting"]["label_en"] == "Meeting night"
        assert by_id["meeting"]["defaults"]["template"] == "detailed"
        # defaults from the built-in survive a partial override
        assert by_id["meeting"]["defaults"]["length"] == "medium"
        assert by_id["clinic"]["defaults"]["trans"] == [{"source": "auto", "target": "en"}]
        assert [s["id"] for s in out] == ["meeting", "service", "class", "interview", "clinic"]
    print("  OK")


def test_expand_name():
    print("Testing scenario name patterns...")
    assert scenarios.expand_name("Service {date}", when=datetime(2026, 12, 7)) == "Service 2026-12-07"
    assert scenarios.expand_name("X {time}", when=datetime(2026, 12, 7, 9, 5)) == "X 09:05"
    assert scenarios.expand_name("") == ""
    print("  OK")


def test_sermon_template():
    print("Testing the sermon summary template...")
    from summarize import TEMPLATES, build_prompt
    assert "sermon" in TEMPLATES
    tpl = TEMPLATES["sermon"]
    assert "Scripture" in tpl["structure_en"] and "经文" in tpl["structure_zh"]
    p_en = build_prompt("en", "sermon", "medium")
    p_zh = build_prompt("zh", "sermon", "medium")
    assert "Scripture & Quotations" in p_en and "经文与引用" in p_zh
    print("  OK")


def test_glossary_plumbing():
    print("Testing glossary hints into every prompt...")
    from summarize import build_prompt, glossary_rule
    g = "王牧师 -> Pastor Wang\n洗禮 -> baptism"
    p = build_prompt("en", "sermon", "medium", glossary=g)
    assert "TERMINOLOGY HINTS" in p and "Pastor Wang" in p
    assert "TERMINOLOGY HINTS" not in build_prompt("en", "action", "medium")
    assert "Pastor Wang" in glossary_rule(g)
    import translate as t
    assert "TERMINOLOGY HINTS" not in t._prompt("auto", "en")
    assert "Pastor Wang" in t._prompt("auto", "en", g)

    from translator import StreamingTranslator
    tr = StreamingTranslator(source="zh", target="en",
                             chat=lambda m, emit=None: "", glossary=g)
    try:
        assert "TERMINOLOGY HINTS" in tr._system()
        tr2 = StreamingTranslator(source="zh", target="en",
                                  chat=lambda m, emit=None: "")
        assert "TERMINOLOGY HINTS" not in tr2._system()
        tr2.stop(timeout=2)
    finally:
        tr.stop(timeout=2)
    print("  OK")


if __name__ == "__main__":
    tests = [test_built_ins, test_user_files, test_expand_name,
             test_sermon_template, test_glossary_plumbing]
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
