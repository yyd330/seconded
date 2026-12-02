#!/usr/bin/env python3
"""Unit tests for tiers.py (model bundle registry, issue #1 phase 1).

Run with: python tests/test_tiers.py
"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tiers


def test_auto_tier_thresholds():
    print("Testing auto tier selection...")
    assert tiers.auto_tier({"mem_gb": 3.5, "gpu": "none", "cores": 4}) == "minimum"
    assert tiers.auto_tier({"mem_gb": 8.0, "gpu": "none", "cores": 8}) == "balanced"
    assert tiers.auto_tier({"mem_gb": 16.0, "gpu": "none", "cores": 12}) == "best"
    assert tiers.auto_tier({"mem_gb": 16.0, "gpu": "nvidia", "cores": 8}) == "best"
    assert tiers.auto_tier({"mem_gb": 8.0, "gpu": "apple", "cores": 8}) == "balanced"
    assert tiers.auto_tier({"mem_gb": None, "gpu": "none", "cores": 4}) == "balanced"
    print("  OK")


def test_bundles_complete_and_permissively_licensed():
    """Every tier defines every slot; only Apache-2.0/MIT ship (issue #1, AC5)."""
    print("Testing bundle completeness + licenses...")
    for tid in tiers.TIER_ORDER:
        b = tiers.bundle(tid)
        assert b["label"] and b["desc"]
        for slot in tiers.SLOTS:
            m = b["slots"][slot]
            assert m["id"] and m["id"] == m["id"].strip()
            assert m["license"] in tiers.ALLOWED_LICENSES, (tid, slot, m["license"])
            assert isinstance(m["ready"], bool)
            alt = m.get("alt")
            if alt:
                assert alt["license"] in tiers.ALLOWED_LICENSES
    for m in tiers.COMMON:
        assert m["license"] in tiers.ALLOWED_LICENSES
    print("  OK")


def test_balanced_final_asr_wired_small_qwen():
    print("Testing balanced final ASR slot...")
    fa = tiers.bundle("balanced")["slots"]["final_asr"]
    assert fa["ready"] and fa["backend"] == "qwen"
    assert fa["id"] == "Qwen/Qwen3-ASR-0.6B"
    fa = tiers.bundle("best")["slots"]["final_asr"]
    assert fa["ready"] and fa["id"] == "Qwen/Qwen3-ASR-1.7B"
    print("  OK")


def test_notices_license_audit():
    print("Testing NOTICES + license audit...")
    text = tiers.notices_markdown()
    assert "Qwen3-ASR-0.6B" in text and "Ming-3.0-tts" in text
    assert "Common components" in text and "silero" in text.lower()
    for banned in ("Hibiki", "IndexTTS", "drama-3", "LFM", "CC BY", "NC-SA"):
        assert banned not in text, f"excluded model/license marker present: {banned}"
    for lic in ("Apache-2.0", "MIT"):
        assert lic in text
    print("  OK")


def test_detect_hardware_sane():
    print("Testing hardware detection...")
    hw = tiers.detect_hardware()
    assert set(hw) == {"mem_gb", "gpu", "cores"}
    assert hw["mem_gb"] is None or hw["mem_gb"] > 0
    assert hw["gpu"] in ("none", "nvidia", "apple")
    assert hw["cores"] > 0
    print("  OK")


def test_api_tiers_endpoint():
    print("Testing GET /api/tiers...")
    import server
    server.app.config["TESTING"] = True
    r = server.app.test_client().get("/api/tiers")
    assert r.status_code == 200
    d = r.get_json()
    assert d["suggested"] in tiers.TIER_ORDER
    assert d["active"] == "off"
    assert {t["id"] for t in d["tiers"]} == set(tiers.TIER_ORDER)
    assert all("slots" in t for t in d["tiers"])
    print("  OK")


def test_apply_tier_swaps_only_wired_slots():
    print("Testing --tier application rules...")
    import argparse
    import server
    saved_env = os.environ.pop("ASR_MODEL", None)
    old_backend, old_model = server.engine.backend_name, server.engine.model_id
    try:
        server.engine.backend_name, server.engine.model_id = "qwen", "Qwen/Qwen3-ASR-1.7B"
        server._apply_tier(argparse.Namespace(tier="balanced", asr_model=None))
        assert server.engine.model_id == "Qwen/Qwen3-ASR-0.6B", "tier final ASR not applied"
        assert server.ACTIVE_TIER == "balanced"
        # an explicit --asr-model always wins over the tier
        server.engine.model_id = "custom/model"
        server._apply_tier(argparse.Namespace(tier="balanced", asr_model="custom/model"))
        assert server.engine.model_id == "custom/model"
        # tiers never touch a backend they were not defined for
        server.engine.backend_name, server.engine.model_id = "faster-whisper", "large-v3"
        server._apply_tier(argparse.Namespace(tier="balanced", asr_model=None))
        assert server.engine.model_id == "large-v3"
    finally:
        server.engine.backend_name, server.engine.model_id = old_backend, old_model
        server.ACTIVE_TIER = "off"
        if saved_env is not None:
            os.environ["ASR_MODEL"] = saved_env
    print("  OK")


if __name__ == "__main__":
    tests = [
        test_auto_tier_thresholds,
        test_bundles_complete_and_permissively_licensed,
        test_balanced_final_asr_wired_small_qwen,
        test_apply_tier_swaps_only_wired_slots,
        test_notices_license_audit,
        test_detect_hardware_sane,
        test_api_tiers_endpoint,
    ]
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
