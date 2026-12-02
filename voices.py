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

"""Pre-enrolled voice profiles — issue #4 (phase 4 of the tier design).

Hard rule (issue #1 consent invariant): dubbing/voice cloning may only ever
use a PRE-ENROLLED profile. There is no on-the-fly cloning: the enrollment
recording (or the explicitly confirmed harvest from the person's own past
meeting) is the consent artifact, stored with the profile; unenrolled speakers
can only ever get a stock voice.

A profile lives in ``~/.local/share/seconded/voices/<name>/`` (override with
SECONDED_VOICES_DIR):

    profile.json   name, created_at, sid (TTS voice id), consent
                   {granted_at, method}, allow_live, embedding, embed_backend
    clip.wav       the 1.5–60 s reference recording (mono WAV)

Nothing is trained: live dubbing conditions the TTS backend with the stored
clip/sid, and live matching compares each utterance's diarization embedding
against the profiles (cosine, `match_threshold`).
"""
import json
import logging
import os
import re
import shutil
import threading
import time

import numpy as np

log = logging.getLogger("voices")

MIN_CLIP_S = 1.5
MAX_CLIP_S = 60.0
SR = 16000

_lock = threading.RLock()
_embedder_override = None


def voices_dir() -> str:
    return os.environ.get(
        "SECONDED_VOICES_DIR",
        os.path.expanduser("~/.local/share/seconded/voices"))


def set_embedder(fn):
    """Inject an embed(audio, sr) -> vector callable (tests; default is the
    shared speaker embedder)."""
    global _embedder_override
    _embedder_override = fn


def _embedder():
    if _embedder_override is not None:
        return _embedder_override
    from diarize import load_embedder
    return load_embedder()


def embedder_available() -> bool:
    if _embedder_override is not None:
        return True
    try:
        _embedder()
        return True
    except Exception:
        return False


_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9 _.-]{0,47}$")


def valid_name(name: str) -> bool:
    """Filesystem-safe, comparable names ('Ann', 'boss-2', '张三' rejected —
    the UI keeps it simple and localizes the display label itself)."""
    return bool(isinstance(name, str) and _NAME_RE.match(name.strip().lower()))


def _slug(name: str) -> str:
    """Filesystem-safe profile directory name. Must never escape
    voices_dir(): '.', '..', anything containing a path separator or NUL is
    rejected here (delete() used to rmtree whatever this returned)."""
    s = (name or "").strip().lower().replace(" ", "_")
    if (not s or s in (".", "..") or os.sep in s
            or (os.altsep and os.altsep in s) or "/" in s or "\0" in s):
        return ""
    return s


def _pdir(name: str) -> str:
    """Profile dir, or '' when the name cannot address one. Callers treat
    '' as 'not found'."""
    s = _slug(name)
    return os.path.join(voices_dir(), s) if s else ""


def _read_wav(path: str):
    import soundfile as sf
    data, sr = sf.read(path, dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    return data, sr


def _next_sid() -> int:
    """Monotonic per-profile TTS voice id. A deleted profile's sid must never
    come back (the TTS lane would clone a stranger's voice under it), so the
    high-water mark lives in a counter file, not in len(profiles)."""
    cf = os.path.join(voices_dir(), ".sid")
    try:
        with open(cf) as f:
            counter = int(f.read().strip())
    except (OSError, ValueError):
        counter = 1000
    used = [int(p.get("sid", 0)) for p in _all(raw=True)]
    sid = max([counter] + used + [1000]) + 1
    try:
        os.makedirs(voices_dir(), exist_ok=True)
        with open(cf, "w") as f:
            f.write(str(sid))
    except OSError:
        pass
    return sid


def enroll(name: str, audio: np.ndarray, sr: int = SR, *,
           consent_method: str = "enrollment-recording",
           allow_live: bool = True) -> dict:
    """Create (or replace) a profile from a reference clip. The caller must
    pass consent explicitly via consent_method — empty/None is rejected, this
    is the invariant that keeps cloning pre-enrolled-only."""
    name = (name or "").strip().lower()
    if not valid_name(name):
        raise ValueError("invalid voice name (use 1-48 chars of a-z 0-9 space _ . -)")
    if not consent_method:
        raise ValueError("consent is required to enroll a voice profile")
    dur = len(audio) / sr if sr else 0.0
    if not (MIN_CLIP_S <= dur <= MAX_CLIP_S):
        raise ValueError(f"reference clip must be {MIN_CLIP_S}-{MAX_CLIP_S}s "
                         f"of speech, got {dur:.1f}s")
    vec = np.asarray(_embedder()(np.asarray(audio, np.float32), sr),
                     dtype=np.float32).ravel()
    n = np.linalg.norm(vec)
    if n <= 0 or not np.all(np.isfinite(vec)):
        raise ValueError("speaker embedding failed — clip too noisy?")
    vec = vec / n
    with _lock:
        d = voices_dir()
        os.makedirs(d, exist_ok=True)
        pdir = _pdir(name)
        if not pdir:
            raise ValueError("invalid voice name (use 1-48 chars of a-z 0-9 space _ . -)")
        existing = _load(pdir)
        sid = existing.get("sid") if existing else None
        if sid is None:
            sid = _next_sid()
        os.makedirs(pdir, exist_ok=True)
        import soundfile as sf
        with open(os.path.join(pdir, "clip.wav"), "wb") as f:
            sf.write(f, np.asarray(audio, np.float32), sr,
                     format="WAV", subtype="PCM_16")
        profile = {
            "name": name,
            "created_at": (existing.get("created_at")
                           or time.strftime("%Y-%m-%dT%H:%M:%S")),
            "sid": int(sid),
            "allow_live": bool(allow_live),
            "consent": {"granted_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "method": consent_method},
            "embedding": vec.tolist(),
            "embed_backend": str(_embedder_override or "speaker"),
        }
        _write_profile(pdir, profile)
    log.info("voice profile enrolled: %s (sid=%s, consent=%s)", name, sid,
             consent_method)
    return profile


def _load(pdir: str) -> dict:
    try:
        with open(os.path.join(pdir, "profile.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_profile(pdir: str, profile: dict):
    """profile.json atomically (tmp + rename): a crash mid-write must not
    leave a profile that _load() silently treats as nonexistent."""
    path = os.path.join(pdir, "profile.json")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(profile, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _all(raw: bool = False) -> list:
    d = voices_dir()
    if not os.path.isdir(d):
        return []
    out = []
    for e in sorted(os.listdir(d)):
        p = _load(os.path.join(d, e))
        if p.get("name"):
            out.append(p if raw else _public(p))
    return out


def _public(p: dict) -> dict:
    """Profile minus the embedding, for API responses."""
    return {k: v for k, v in p.items() if k != "embedding"}


def list_profiles() -> list:
    with _lock:
        return _all()


def get(name: str) -> "dict | None":
    with _lock:
        pdir = _pdir(name or "")
        return (_load(pdir) if pdir else None) or None


def delete(name: str) -> bool:
    with _lock:
        pdir = _pdir(name or "")     # '' for '../'-style names: never rmtree
        if pdir and os.path.isdir(pdir):
            shutil.rmtree(pdir)
            log.info("voice profile deleted: %s", name)
            return True
    return False


def set_allow_live(name: str, allow: bool) -> "dict | None":
    with _lock:
        pdir = _pdir(name or "")
        p = _load(pdir) if pdir else {}
        if not p:
            return None
        p["allow_live"] = bool(allow)
        _write_profile(pdir, p)
        return _public(p)


def dubbable_profiles() -> list:
    """Profiles dubbing may use: enrolled, consent on record, live dubbing
    allowed. The consent check is deliberately strict — a missing consent
    block (tampered/hand-edited store) is never dubbable."""
    return [p for p in _all(raw=True)
            if p.get("consent", {}).get("granted_at") and p.get("allow_live")]


def match(embedding, threshold: float = None) -> "dict | None":
    """Nearest enrolled voice above threshold for this utterance embedding,
    or None — None means 'stock voice', never an unenrolled person."""
    if embedding is None:
        return None
    threshold = float(threshold if threshold is not None else
                      os.environ.get("SECONDED_VOICE_MATCH", "0.55"))
    v = np.asarray(embedding, dtype=np.float32).ravel()
    n = np.linalg.norm(v)
    if n <= 0:
        return None
    v = v / n
    best, best_sim = None, -1.0
    for p in dubbable_profiles():
        e = np.asarray(p.get("embedding") or [], dtype=np.float32)
        if e.size != v.size:
            continue
        sim = float(v @ (e / (np.linalg.norm(e) + 1e-9)))
        if sim > best_sim:
            best, best_sim = p, sim
    if best is not None and best_sim >= threshold:
        return best
    return None


def voice_for_embedding(embedding, threshold: float = None):
    """TTS `voice` argument for one utterance: the profile's sid when an
    enrolled voice matches, else None (stock voice / silent)."""
    p = match(embedding, threshold)
    return (str(p["sid"]), p["name"]) if p else (None, None)
