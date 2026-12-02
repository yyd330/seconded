#!/usr/bin/env python3
"""Unit tests for report.py (markdown/PDF rendering helpers).

Run with: .venv/bin/python -m pytest tests/test_report.py -q
"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from diarize import SpeakerSegment
import report

SUMMARY_FILE = """# Meeting summary — 20260101-101010

Language: en · Template: Action-focused
Duration: 00:01:00.00
Speakers: 2
Processing: transcription 12 s · summary 30 s
Transcribed by: Qwen3-ASR
Summarized by: some-model @ http://127.0.0.1:8080/v1/chat/completions

## Decisions Made
- Ship on Friday

## Action Items
- [ ] **Fix the release** — Owner: Sam — Deadline: no deadline
- [x] **Land the fix** — Owner: Sam — Deadline: today
"""


def test_strip_summary_header_removes_full_header():
    body = report.strip_summary_header(SUMMARY_FILE)
    assert body.startswith("## Decisions Made")
    for leak in ("Meeting summary —", "Processing:", "Transcribed by:",
                 "Summarized by:", "Language:"):
        assert leak not in body, f"header line leaked: {leak}"


def test_strip_summary_header_tolerates_no_header():
    md = "## Summary\n\n- plain body\n"
    assert report.strip_summary_header(md) == md.strip()
    assert report.strip_summary_header("") == ""
    assert report.strip_summary_header(None) == ""


def test_combined_markdown_has_no_header_leak():
    segs = [SpeakerSegment(0.0, 5.0, "hello", 0),
            SpeakerSegment(5.0, 9.0, "hola", 1)]
    md = report.combined_markdown(segs, SUMMARY_FILE, {"Language": "en"})
    assert "# Summary" in md and "## Action Items" in md
    assert "Processing:" not in md and "Transcribed by:" not in md
    assert "Speaker 1" in md and "Speaker 2" in md


def test_md_to_html_renders_checkboxes():
    html = report._md_to_html("- [ ] **Fix the release** — Owner: Sam\n"
                              "- [x] Land the fix\n")
    assert "☐" in html and "☑" in html
    assert "[ ]" not in html and "[x]" not in html
    assert "<b>Fix the release</b>" in html


def test_summary_and_combined_html_strip_header():
    html = report.summary_html(SUMMARY_FILE, {"Language": "en"})
    assert "Summarized by: some-model" not in html   # file header gone…
    assert "Language: en" in html                     # …rendered meta kept
    assert "☐" in html
    html2 = report.combined_html([SpeakerSegment(0, 1, "x", 0)], SUMMARY_FILE)
    assert "Processing:" not in html2


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
