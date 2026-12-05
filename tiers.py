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

"""Tiered model bundles — groundwork for the design in GitHub issue #1.

Three user-selectable tiers (a quality/speed dial, never a feature gate),
each a bundle of four model slots, plus common always-on components:

    slots: live_asr   live lane (~1 s behind speech): the streaming model
                      paints the partials, the slot's `commit` model produces
                      the committed utterance text that translation + dubbing
                      build on (issue #2 live-quality review)
           final_asr  accurate post-meeting transcription pass
           llm        translation + summary (OpenAI-compatible endpoint)
           tts        server-side streaming voice for translated output

    ⚡ minimum  ~4 GB RAM
    ⚖️ balanced ~7 GB — default recommendation for new installs
    👑 best     16 GB+ / GPU

This is phase 1 of that plan: the machine-readable registry, hardware
auto-detection ("detected 8 GB — suggesting balanced"), license bookkeeping
(NOTICES), and `server.py --tier auto` applying the slots that already have
a wired backend. Slots whose backend has not landed yet are marked
``ready: False`` — they are declared here so phases 2+ (streaming ASR,
online diarization, resident streaming translator, streaming TTS, voice
profiles) fill them in without re-deriving the bundle definitions.

The model choices and licenses below follow the audit recorded in issue #1
(verified against the Hugging Face API on 2026-12-01): only Apache-2.0 and
MIT models ship in bundles; the Custom/Advanced escape hatch — pointing the
llm slot at the user's own OpenAI-compatible server — is always available.
"""
from __future__ import annotations

import copy
import functools
import os
import shutil
import subprocess
import sys

TIER_ORDER = ("minimum", "balanced", "best")
SLOTS = ("live_asr", "final_asr", "llm", "tts")

#: Only permissively licensed models may ship in a tier bundle (issue #1,
#: acceptance criterion 5). Tests enforce this over the whole registry.
ALLOWED_LICENSES = {"Apache-2.0", "MIT"}


def _m(model_id: str, license: str, *, approx_mb: int | None = None,
       ready: bool = False, backend: str | None = None, note: str = "",
       alt: "dict | None" = None, commit: "dict | None" = None,
       gguf: "dict | None" = None):
    """One model slot entry. `ready` = Seconded can already load/use it.
    `alt` = secondary model the slot switches to for some inputs.
    `commit` = secondary model that produces the slot's committed output
    while the primary one streams (live_asr: partials vs final utterance text).
    `gguf` = {repo, file} — the concrete single-file download (llm slot),
    fetchable as-is by llm_setup.py."""
    return {"id": model_id, "license": license, "approx_mb": approx_mb,
            "ready": ready, "backend": backend, "note": note, "alt": alt,
            "commit": commit, "gguf": gguf}


#: live_asr partial lane — still the best small Apache-2.0 zh+en streaming
#: transducer in the sherpa zoo (2026-12-03 review: the 2025 kroko /
#: PengChengStarling successors are English-only or license-unclear); every
#: tier streams with it and differs in the COMMIT lane model below, which is
#: what the transcript, live translation and dubbing actually build on.
_LIVE_STREAM = ("csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-"
                "zh-en-2023-02-20")


def _live(commit_id: str, commit_mb: int, note: str,
          commit_note: str) -> dict:
    return _m(_LIVE_STREAM, "Apache-2.0", approx_mb=200, ready=True,
              backend="hybrid", note=note,
              commit=_m(commit_id, "MIT", approx_mb=commit_mb, ready=True,
                        backend="faster-whisper",
                        note="committed live text (multilingual, language-"
                             "detecting; what translation + dubbing build "
                             f"on) — {commit_note}"))


#: The llm slot uses any OpenAI-compatible server you already run (point
#: SECONDED_LLM_URL / SUMMARY_API_URL at it, or --llm-launch a GGUF). When
#: nothing is configured or discovered, Seconded installs exactly this GGUF
#: plus a llama.cpp runtime on first launch (llm_setup.py) — the slot is
#: never silently skipped. Opt out with --llm-install off.
_TURBO_LLM = ("any OpenAI-compatible server works too (SECONDED_LLM_URL / "
              "SUMMARY_API_URL, or --llm-launch your own GGUF); with nothing "
              "configured or found, this GGUF + a llama.cpp runtime "
              "auto-install on first launch (--llm-install off to disable)")


def _llm(gguf_repo: str, gguf_file: str, approx_mb: int,
         note: str) -> dict:
    return _m(gguf_repo, "Apache-2.0", approx_mb=approx_mb, ready=True,
              backend="llama-server", note=note,
              gguf={"repo": gguf_repo, "file": gguf_file})

TIER_META = {
    "minimum": {"label": "⚡ Minimum", "ram_gb": 4,
                "desc": "Smallest footprint: streaming zh+en partials with "
                        "whisper-base committed live text; same small model "
                        "for the post-meeting pass."},
    "balanced": {"label": "⚖️ Balanced", "ram_gb": 7, "default": True,
                 "desc": "Recommended default: streaming partials + "
                         "whisper-small committed live text (multilingual) + "
                         "accurate post-meeting pass."},
    "best": {"label": "👑 Best", "ram_gb": 16,
             "desc": "16 GB+ or GPU machines: strongest models in every slot "
                     "— whisper large-v3-turbo commits the live lane."},
}

TIERS = {
    "minimum": {
        "slots": {
            "live_asr": _live("Systran/faster-whisper-base", 145,
                              "streaming partials RTF ≈0.05 on CPU (issue #2); "
                              "commits multilingual (issue #2 live-quality review)",
                              "≈0.5 s/utterance on a 4 GB CPU box"),
            "final_asr": _m("sherpa-onnx/streaming-zipformer-bilingual-zh-en",
                            "Apache-2.0", approx_mb=100,
                            note="same streaming model for the post-meeting pass"),
            "llm": _llm("unsloth/Qwen3.5-2B-GGUF", "Qwen3.5-2B-Q4_K_M.gguf",
                        1280, "Q4_K_M — fits ~4 GB boxes; " + _TURBO_LLM),
            "tts": _m("kokoro-int8-multi-lang-v1_1 (Kokoro-82M)", "Apache-2.0",
                      approx_mb=600, ready=True, backend="sherpa-onnx",
                      note="zh+en dubbing voice, auto-downloaded on first use "
                           "(--tts-backend auto, issue #3); Ming-3.0-tts int8 "
                           "removes a tier-up candidate"),
        },
    },
    "balanced": {
        "slots": {
            "live_asr": _live("Systran/faster-whisper-small", 484,
                              "streaming partials RTF ≈0.05 on CPU (issue #2); "
                              "commits multilingual, ~2 s ahead of real time "
                              "on Apple/Coffee-lake CPUs (measured 2026-12-03)",
                              "~3x the accuracy of base on short utterances"),
            "final_asr": _m("Qwen/Qwen3-ASR-0.6B", "Apache-2.0", approx_mb=1800,
                            ready=True, backend="qwen",
                            note="accurate post-meeting pass via the existing qwen backend"),
            "llm": _llm("unsloth/Qwen3.5-4B-GGUF", "Qwen3.5-4B-Q4_K_M.gguf",
                        2740, "Q4_K_M — the quality/footprint default; "
                        + _TURBO_LLM),
            "tts": _m("kokoro-int8-multi-lang-v1_1 (Kokoro-82M)", "Apache-2.0",
                      approx_mb=600, ready=True, backend="sherpa-onnx",
                      note="zh+en dubbing voice, auto-downloaded on first use "
                           "(--tts-backend auto, issue #3); fp16/Ming-3.0-tts "
                           "for stronger hardware"),
        },
    },
    "best": {
        "slots": {
            "live_asr": _live("deepdml/faster-whisper-large-v3-turbo-ct2", 1618,
                              "streaming partials RTF ≈0.05 on CPU (issue #2); "
                              "live text approaches the final-pass model's "
                              "(issue #2b: the unwired streaming-whisper "
                              "upgrade this replaces)",
                              "near-final-pass live quality on 16 GB+/GPU"),
            "final_asr": _m("Qwen/Qwen3-ASR-1.7B", "Apache-2.0", approx_mb=3600,
                            ready=True, backend="qwen",
                            note="today's default model"),
            "llm": _llm("unsloth/Qwen3.5-9B-GGUF", "Qwen3.5-9B-Q4_K_M.gguf",
                        5680, "Q4_K_M — strongest bundle default; "
                        + _TURBO_LLM),
            "tts": _m("Qwen/Qwen3-TTS-12Hz-1.7B-Base", "Apache-2.0", approx_mb=3400,
                      note="voice-preserving dubbing via enrolled profiles "
                           "(voices.py, issues #3/#4); runs on the Kokoro int8 "
                           "auto voice until bundled"),
        },
    },
}

#: Common components every tier ships with (issue #1: "Common to all tiers").
COMMON = [
    _m("silero-vad (ONNX mirror)", "MIT", approx_mb=2,
       ready=True, note="voice activity gating; recheck upstream license before release"),
    _m("speechbrain/spkrec-ecapa-voxceleb", "Apache-2.0", approx_mb=80,
       ready=True, note="speaker diarization embeddings (shared with the "
                        "online live speaker tracker, issue #2)"),
    _m("inworld/voice-isolator-64m", "Apache-2.0", approx_mb=64,
       note="optional noisy-room cleanup"),
    _m("ggml-org/llama.cpp (llama-server binary)", "MIT", approx_mb=45,
       ready=True, backend="llama-server",
       note="resident inference runtime for the llm slot; one-time download "
            "of the official prebuilt release for this platform "
            "(llm_setup.py) — --llm-install off disables the auto-install"),
]


# ------------------------------------------------------------------ queries

def bundle(tier_id: str) -> dict:
    """Deep copy of {meta..., slots: {slot: model}} for one tier."""
    meta = TIER_META[tier_id]              # KeyError = caller bug, be loud
    out = {"id": tier_id, **copy.deepcopy(meta),
           "slots": copy.deepcopy(TIERS[tier_id]["slots"])}
    return out


def describe(tier_id: str) -> dict:
    """API-friendly view: same as bundle() but with slot alternatives inlined."""
    return bundle(tier_id)


# ------------------------------------------------------------------ hardware

def _total_ram_gb() -> "float | None":
    try:
        if sys.platform == "darwin":
            r = subprocess.run(["sysctl", "-n", "hw.memsize"],
                               capture_output=True, text=True, timeout=5)
            return round(int(r.stdout.strip()) / 1024 ** 3, 1)
        if os.name == "nt":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            st = MEMORYSTATUSEX()
            st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return None
            return round(st.ullTotalPhys / 1024 ** 3, 1)
        if os.sysconf_names.get("SC_PHYS_PAGES"):
            return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
                         / 1024 ** 3, 1)
    except Exception:
        pass
    return None


def _gpu_kind() -> str:
    """Coarse GPU probe: 'nvidia' | 'apple' | 'none' (no torch import — this
    runs before any ML deps are necessarily present)."""
    if sys.platform == "darwin":
        return "apple"
    if shutil.which("nvidia-smi") or os.environ.get("NVIDIA_VISIBLE_DEVICES"):
        return "nvidia"
    return "none"


@functools.lru_cache(maxsize=1)
def detect_hardware() -> dict:
    """{mem_gb, gpu, cores} — cached; probe failures degrade to None/none."""
    return {"mem_gb": _total_ram_gb(), "gpu": _gpu_kind(),
            "cores": os.cpu_count() or 0}


def auto_tier(hw: "dict | None" = None) -> str:
    """Pick a tier from detected hardware (issue #1: 8 GB → balanced;
    ≥16 GB or a real GPU with headroom → best; small boxes → minimum)."""
    hw = hw or detect_hardware()
    mem = hw.get("mem_gb")
    gpu = hw.get("gpu", "none")
    if gpu in ("nvidia", "apple") and (mem if mem is not None else 99) >= 12:
        return "best"
    if mem is None:
        return "balanced"                  # unknown: the default recommendation
    if mem >= 14:
        return "best"
    if mem >= 6:
        return "balanced"
    return "minimum"


# ------------------------------------------------------------------ licenses

def notices_markdown() -> str:
    """Markdown license table for every model that may ship in a bundle
    (issue #1: 'ship a NOTICES file listing model + license per slot')."""
    seen = []
    lines = [
        "# Model notices",
        "",
        "Every model Seconded may bundle or download, with its license.",
        "Generated by `python tiers.py` from the registry in `tiers.py`",
        "(license audit: see GitHub issue #1, verified 2026-12-01 via the",
        "Hugging Face API). Bundles marked *pending* are declared but their",
        "backend has not landed yet.",
        "",
    ]
    for tier_id in TIER_ORDER:
        meta = TIER_META[tier_id]
        lines += [f"## {meta['label']} tier (~{meta['ram_gb']} GB)", "",
                  "| Slot | Model | License | ~Size | Status |",
                  "|---|---|---|---|---|"]
        for slot in SLOTS:
            m = TIERS[tier_id]["slots"][slot]
            lane = [m] + ([m["alt"]] if m.get("alt") else []) \
                   + ([m["commit"]] if m.get("commit") else [])
            for m in lane:
                status = "ready" if m["ready"] else "pending"
                size = f"{m['approx_mb']} MB" if m["approx_mb"] else "—"
                lines.append(f"| {slot} | {m['id']} | {m['license']} | {size} | {status} |")
                if m not in seen:
                    seen.append(m)
        lines.append("")
    lines += ["## Common components (all tiers)", "",
              "| Model | License | Notes |", "|---|---|---|"]
    for m in COMMON:
        lines.append(f"| {m['id']} | {m['license']} | {m['note']} |")
        if m not in seen:
            seen.append(m)
    lines += ["", "User-supplied models (Custom/Advanced mode) keep their own",
              "licenses; Seconded never redistributes them.", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    print(notices_markdown())
