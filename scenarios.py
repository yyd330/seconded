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

"""Scenario presets — "what kind of room is this?"

A scenario is a named bundle of *defaults* (summary template, suggested
translation pairs, glossary, preferred audience view, session-name pattern).
It never starts anything by itself and adds no pipeline branches: /start
applies its defaults to the knobs that already exist, and the UI shows the
cards on the start page (Meeting / Church service / Class…).

Built-ins live here; users drop JSON files of the same shape into
~/.config/seconded/scenarios/*.json to override a built-in (same id) or add
their own (clinic, wedding, conference…). Malformed user files are skipped —
a typo must not stop the server from starting a session.
"""
import json
import logging
import os
import re

log = logging.getLogger("scenarios")

_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

BUILT_INS = {
    "meeting": {
        "label_en": "Meeting",
        "icon": "💼",
        "hint_en": "Notes, decisions and action items from a discussion.",
        "defaults": {
            "template": "action",
            "length": "medium",
            "summary_lang": "auto",
            "glossary": "",
            "trans": [],
            "default_view": "console",
            "name_pattern": "",
        },
    },
    "service": {
        "label_en": "Church service",
        "icon": "⛪",
        "hint_en": "One speaker, live captions for the congregation, sermon notes.",
        "defaults": {
            "template": "sermon",
            "length": "medium",
            "summary_lang": "auto",
            # suggested, never auto-enabled (translation must be a deliberate
            # click — it puts load on the local LLM slot)
            "trans": [{"source": "zh", "target": "en"}],
            "glossary": "",
            "default_view": "captions",
            "name_pattern": "Service {date}",
        },
    },
    "class": {
        "label_en": "Class / lecture",
        "icon": "🎓",
        "hint_en": "Lecture or study session; translated reading for attendees.",
        "defaults": {
            "template": "lecture",
            "length": "medium",
            "summary_lang": "auto",
            "trans": [],
            "glossary": "",
            "default_view": "captions",
            "name_pattern": "Class {date}",
        },
    },
    "interview": {
        "label_en": "Interview",
        "icon": "🎙",
        "hint_en": "Two voices, a faithful record of what was asked and said.",
        "defaults": {
            "template": "interview",
            "length": "long",
            "summary_lang": "auto",
            "trans": [],
            "glossary": "",
            "default_view": "console",
            "name_pattern": "",
        },
    },
}

# keys a scenario defaults block may set — anything else is ignored (and an
# unknown summary template id is dropped by the server side anyway)
DEFAULT_KEYS = ("template", "length", "summary_lang", "glossary", "trans",
                "default_view", "name_pattern")


def scenarios_dir() -> str:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "seconded", "scenarios")
    base = (os.environ.get("XDG_CONFIG_HOME")
            or os.path.join(os.path.expanduser("~"), ".config"))
    return os.path.join(base, "seconded", "scenarios")


def _valid_trans(pairs) -> "list[dict]":
    """Keep well-formed {source, target} suggestions; drop the rest silently."""
    from translate import TARGET_LANGUAGES
    out = []
    if isinstance(pairs, list):
        for p in pairs:
            if not isinstance(p, dict):
                continue
            tgt = p.get("target")
            src = p.get("source", "auto")
            if (tgt in TARGET_LANGUAGES and tgt != src
                    and (src == "auto" or src in TARGET_LANGUAGES)):
                out.append({"source": src, "target": tgt})
    return out


def _clean(sid: str, raw: dict) -> "dict | None":
    """Normalize one scenario dict; None when unusable."""
    if not isinstance(raw, dict):
        return None
    defaults = dict(BUILT_INS.get(sid, {}).get("defaults", {}))
    d = raw.get("defaults")
    if isinstance(d, dict):
        for k, v in d.items():
            if k in DEFAULT_KEYS:
                defaults[k] = v
    defaults["glossary"] = str(defaults.get("glossary") or "")
    defaults["trans"] = _valid_trans(defaults.get("trans"))
    if defaults.get("name_pattern") and "{date}" not in defaults["name_pattern"]:
        defaults["name_pattern"] += " {date}"
    return {
        "id": sid,
        "label_en": str(raw.get("label_en") or sid),
        "icon": str(raw.get("icon") or "🎙"),
        "hint_en": str(raw.get("hint_en") or ""),
        "defaults": defaults,
    }


def all_scenarios(dir_override: str = None) -> "list[dict]":
    """Built-ins first (in declared order), then user files; a user file with
    a built-in id replaces it. Sorted list order = start-page card order."""
    # built-ins go through _clean too: they gain their id and callers get a
    # fresh copy — mutating the result must never corrupt BUILT_INS
    out = [_clean(k, BUILT_INS[k]) for k in BUILT_INS]
    d = dir_override if dir_override is not None else scenarios_dir()
    try:
        names = sorted(os.listdir(d))
    except OSError:
        names = []
    by_id = {s["id"]: i for i, s in enumerate(out)}
    for fn in names:
        if not fn.endswith(".json"):
            continue
        sid = fn[:-5]
        if not _NAME_RE.fullmatch(sid):
            continue
        try:
            with open(os.path.join(d, fn)) as f:
                raw = json.load(f)
        except (OSError, ValueError) as e:
            log.warning("ignoring scenario %s: %s", fn, e)
            continue
        cleaned = _clean(sid, raw)
        if cleaned is None:
            log.warning("ignoring scenario %s: not an object", fn)
            continue
        if sid in by_id:
            out[by_id[sid]] = cleaned
        else:
            out.append(cleaned)
    return out


def get(sid: str, dir_override: str = None) -> "dict | None":
    for s in all_scenarios(dir_override):
        if s["id"] == sid:
            return s
    return None


def expand_name(pattern: str, when=None) -> str:
    """"Service {date}" → "Service 2026-12-07" ({time} also available)."""
    if not pattern:
        return ""
    from datetime import datetime
    now = when or datetime.now()
    return (pattern.replace("{date}", now.strftime("%Y-%m-%d"))
                  .replace("{time}", now.strftime("%H:%M")))
