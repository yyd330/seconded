#!/usr/bin/env python3
"""Tests for llm_setup.py — the never-skip LLM slot (discovery, llama.cpp
runtime install, GGUF fetch, bring-up orchestration) and its server wiring.
Stands alone (`python tests/test_llm_setup.py`) or under pytest. No network:
everything HTTP goes through an injected fake requests module."""
import io
import json
import os
import sys
import tarfile
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import llm_setup  # noqa: E402


class FakeResponse:
    def __init__(self, body=b"", status=200, headers=None):
        self.body, self.status_code = body, status
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=0):
        for i in range(0, len(self.body), max(chunk_size, 1)):
            yield self.body[i:i + chunk_size]

    def json(self):
        return json.loads(self.body)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_requests(routes):
    """A stand-in requests module: routes maps URL (or prefix+*) → response."""
    def get(url, **kw):
        for pat, resp in routes.items():
            if url == pat or (pat.endswith("*") and url.startswith(pat[:-1])):
                if isinstance(resp, Exception):
                    raise resp
                return resp
        raise AssertionError(f"unexpected URL fetched: {url}")
    m = types.ModuleType("requests")
    m.get = get
    return m


def test_platform_assets():
    print("Testing llama.cpp platform asset mapping...")
    cases = {("darwin", "arm64"): ("macos-arm64", "tar.gz"),
             ("darwin", "x86_64"): ("macos-x64", "tar.gz"),
             ("linux", "x86_64"): ("ubuntu-x64", "tar.gz"),
             ("linux", "aarch64"): ("ubuntu-arm64", "tar.gz"),
             ("win32", "AMD64"): ("win-cpu-x64", "zip"),
             ("win32", "arm64"): ("win-cpu-arm64", "zip")}
    for (system, machine), want in cases.items():
        assert llm_setup._platform_asset(system, machine) == want, (system, machine)
    try:
        llm_setup._platform_asset("plan9", "mips")
        raise AssertionError("unsupported platform must raise")
    except RuntimeError as e:
        assert "no prebuilt" in str(e)
    print("  OK")


def test_release_parsing():
    print("Testing nightly tag + asset selection...")
    latest = {"tag_name": "v1.1.1",
              "body": "## Assets\n**Nightly build:** [b12977](https://x)\n"}
    assert llm_setup._nightly_tag(latest) == "b12977"
    assert llm_setup._nightly_tag({"tag_name": "b9", "body": ""}) == "b9"

    release = {"tag_name": "b12977", "assets": [
        {"name": "llama-b12977-bin-macos-arm64.tar.gz",
         "browser_download_url": "https://gh/x/macos-arm64.tar.gz",
         "digest": "sha256:cafe", "size": 17066377},
        {"name": "llama-b12977-bin-win-cpu-x64.zip",
         "browser_download_url": "https://gh/x/win.zip"},
    ]}
    real = llm_setup._platform_asset
    try:
        llm_setup._platform_asset = lambda **kw: ("macos-arm64", "tar.gz")
        asset, url, digest = llm_setup._pick_asset(release)
        assert url.endswith("macos-arm64.tar.gz") and digest == "cafe"
        llm_setup._platform_asset = lambda **kw: ("win-cpu-x64", "zip")
        _a, url, digest = llm_setup._pick_asset(release)
        assert url.endswith("win.zip") and digest is None
        llm_setup._platform_asset = lambda **kw: ("ubuntu-x64", "tar.gz")
        try:
            llm_setup._pick_asset(release)
            raise AssertionError("missing asset must raise")
        except RuntimeError as e:
            assert "no bin-ubuntu-x64" in str(e)
    finally:
        llm_setup._platform_asset = real
    print("  OK")


def test_download_verify_extract():
    print("Testing download sha256 verification + extraction...")
    import hashlib
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        info = tarfile.TarInfo("build/bin/llama-server")
        payload = b"#!/bin/sh\necho fake\n"
        info.size = len(payload)
        t.addfile(info, io.BytesIO(payload))
    blob = buf.getvalue()
    sha = hashlib.sha256(blob).hexdigest()
    llm_setup.requests = fake_requests({"https://gh/x.bin": FakeResponse(blob)})
    try:
        tmp = tempfile.mkdtemp()
        dest = os.path.join(tmp, "dl.bin")
        llm_setup._download("https://gh/x.bin", dest, sha)
        into = os.path.join(tmp, "out")
        os.makedirs(into)
        binary = llm_setup._extract(dest, "tar.gz", into)
        assert binary.endswith(os.path.join("build", "bin", "llama-server"))
        assert os.access(binary, os.X_OK)

        # corrupt digest: rejected and the partial file removed
        try:
            llm_setup._download("https://gh/x.bin", dest, "0" * 64)
            raise AssertionError("digest mismatch must raise")
        except RuntimeError as e:
            assert "sha256" in str(e) and not os.path.exists(dest)
    finally:
        del llm_setup.requests
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    print("  OK")


def test_discovery():
    print("Testing local LLM discovery...")
    calls = []

    def fake_probe(host, port, timeout):
        calls.append((host, port))
        if port == 11434:
            return True, ["qwen3.5:9b"]
        return False, []
    real = llm_setup._probe
    try:
        llm_setup._probe = fake_probe
        found = llm_setup.discover()
        assert found["url"] == "http://127.0.0.1:11434/v1/chat/completions"
        assert found["model"] == "qwen3.5:9b" and "Ollama" in found["label"]
        llm_setup._probe = lambda h, p, t: (p == 1234, [])
        found = llm_setup.discover()
        assert found["model"] == "local-model"    # nothing loaded yet
        llm_setup._probe = lambda h, p, t: (False, [])
        assert llm_setup.discover() is None
    finally:
        llm_setup._probe = real
    print("  OK")


def test_gguf_selection():
    print("Testing GGUF file fallback selection...")
    tree = [{"path": p} for p in
            ["Qwen3.5-2B-Q8_0.gguf", "Qwen3.5-2B-Q4_K_S.gguf",
             "mmproj-F16.gguf", "Qwen3.5-2B-Q4_0.gguf"]]
    llm_setup.requests = fake_requests(
        {"https://huggingface.co/api/models/*": FakeResponse(
            json.dumps(tree).encode())})
    try:
        assert llm_setup._pick_gguf_file("x/y", "Qwen3.5-2B-Q4_K_S.gguf") \
            == "Qwen3.5-2B-Q4_K_S.gguf"
        # wanted missing -> first Q4_K_S (no Q4_K_M here), never mmproj
        assert llm_setup._pick_gguf_file("x/y", "Qwen3.5-2B-Q4_K_M.gguf") \
            == "Qwen3.5-2B-Q4_K_S.gguf"
    finally:
        del llm_setup.requests
    # unreachable listing keeps the configured name (hf error stays actionable)
    llm_setup.requests = fake_requests({"https://huggingface.co/*":
                                        ConnectionError("offline")})
    try:
        assert llm_setup._pick_gguf_file("x/y", "wanted.gguf") == "wanted.gguf"
    finally:
        del llm_setup.requests
    print("  OK")


def test_hf_mirror_and_xet_default():
    print("Testing HF_ENDPOINT mirror + Xet disabled by default...")
    # a firewalled cas-server.xethub.hf.co hangs Xet downloads silently —
    # Seconded defaults to the classic (proxy-friendly) CDN path
    assert os.environ.get("HF_HUB_DISABLE_XET") == "1", \
        "llm_setup must setdefault HF_HUB_DISABLE_XET=1 at import"
    tree = [{"path": "A-Q4_K_M.gguf"}]
    old_base = llm_setup.HF_BASE
    try:
        # _pick_gguf_file must ask the mirror when HF_ENDPOINT points at one
        llm_setup.HF_BASE = "https://hf-mirror.com"
        llm_setup.requests = fake_requests(
            {"https://hf-mirror.com/api/models/*":
             FakeResponse(json.dumps(tree).encode())})
        assert llm_setup._pick_gguf_file("x/y", "A-Q4_K_M.gguf") == "A-Q4_K_M.gguf"
    finally:
        llm_setup.HF_BASE = old_base
        del llm_setup.requests
    print("  OK")


def test_os_trust_store():
    print("Testing OS trust store patch (corporate TLS interception)...")
    # corporate proxies re-sign TLS with a root CA only the OS store knows;
    # urllib3 must get truststore contexts so requests/huggingface_hub verify
    # like the browser instead of failing "self-signed certificate in chain"
    flag0 = llm_setup.OS_TRUST_STORE
    try:
        # an explicit CA bundle always wins — no patch
        os.environ["SSL_CERT_FILE"] = "/tmp/explicit-ca.pem"
        llm_setup.OS_TRUST_STORE = False
        llm_setup.use_os_trust_store()
        assert llm_setup.OS_TRUST_STORE is False, \
            "explicit SSL_CERT_FILE must suppress the patch"
        del os.environ["SSL_CERT_FILE"]
        try:
            import truststore
            import urllib3.connection
        except ImportError:
            print("  (truststore absent — graceful no-op path verified)")
            return
        llm_setup.use_os_trust_store()
        assert llm_setup.OS_TRUST_STORE is True
        ctx = urllib3.connection.create_urllib3_context()
        assert isinstance(ctx, truststore.SSLContext), type(ctx)
        import ssl
        ctx2 = urllib3.connection.create_urllib3_context(
            cert_reqs=ssl.CERT_NONE)
        assert ctx2.verify_mode == ssl.CERT_NONE
        assert ctx2.check_hostname is False
        # the patch is surgical: stdlib server contexts stay untouched
        srv = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        assert not isinstance(srv, truststore.SSLContext)
        print("  OK")
    finally:
        llm_setup.OS_TRUST_STORE = flag0
        os.environ.pop("SSL_CERT_FILE", None)


def test_tier_gguf_registry():
    print("Testing tier gguf registry entries...")
    import tiers
    for tid in tiers.TIER_ORDER:
        g = llm_setup.tier_gguf(tid)
        assert "/" in g["repo"] and g["file"].endswith(".gguf"), g
        assert g["approx_mb"] and g["approx_mb"] > 500, g
        slot = tiers.bundle(tid)["slots"]["llm"]
        assert slot["ready"] and slot["backend"] == "llama-server", tid
        assert slot["license"] in tiers.ALLOWED_LICENSES
    print("  OK")


def test_bring_up_paths():
    print("Testing bring_up orchestration (found / install / disk guard)...")
    real = {k: getattr(llm_setup, k)
            for k in ("discover", "install_runtime", "fetch_model", "disk_ok")}
    try:
        # 1. an already-running server is adopted — no install, no download
        llm_setup.discover = lambda **kw: {
            "url": "http://127.0.0.1:1234/v1/chat/completions",
            "model": "qwen3.5-4b", "label": "LM Studio at 127.0.0.1:1234"}
        llm_setup.install_runtime = lambda **kw: (_ for _ in ()).throw(
            AssertionError("must not install when something answers"))
        res = llm_setup.bring_up("balanced")
        assert res["kind"] == "found" and res["proc"] is None
        assert res["model"] == "qwen3.5-4b"
        assert llm_setup.status()["phase"] == "found"

        # 2. nothing around -> runtime + GGUF + managed launch
        llm_setup.discover = lambda **kw: None
        llm_setup.install_runtime = lambda progress=None: "/cache/llama/b1/llama-server"
        llm_setup.fetch_model = lambda repo, file, progress=None, **kw: f"/cache/{file}"
        seen = {}

        def launcher(path, port, model_name, binary, ready_timeout):
            seen.update(path=path, port=port, model_name=model_name,
                        binary=binary, timeout=ready_timeout)
            return None, f"http://127.0.0.1:{port}/v1/chat/completions"
        res = llm_setup.bring_up("minimum", port=9090, launcher=launcher)
        assert res["kind"] == "installed" and res["model"] == llm_setup.MODEL_ALIAS
        assert seen["binary"] == "/cache/llama/b1/llama-server"
        assert seen["path"] == "/cache/Qwen3.5-2B-Q4_K_M.gguf"
        assert seen["port"] == 9090 and seen["timeout"] > 180
        assert llm_setup.status()["phase"] == "ready"
        assert res["url"].endswith("/v1/chat/completions")

        # 3. disk guard fires before any download
        llm_setup.disk_ok = lambda need: False
        try:
            llm_setup.bring_up("best")
            raise AssertionError("disk guard must raise")
        except RuntimeError as e:
            assert "disk space" in str(e)
    finally:
        for k, v in real.items():
            setattr(llm_setup, k, v)
    print("  OK")


def test_server_wiring():
    print("Testing server auto-setup wiring...")
    import argparse
    import server
    assert server.llm_setup is llm_setup
    assert callable(server._bring_up_local_llm)
    bare = argparse.Namespace(summary_url=None, llm_url=None, llm_launch=None)
    saved = {k: os.environ.pop(k, None) for k in
             ("SUMMARY_API_URL", "SECONDED_LLM_URL", "LM_STUDIO_URL",
              "LM_STUDIO_MODEL")}
    try:
        assert server._llm_configured(bare) is False
        assert server._llm_configured(
            argparse.Namespace(summary_url="http://x/v1/chat/completions",
                               llm_url=None, llm_launch=None)) is True
        os.environ["SECONDED_LLM_URL"] = "http://box:1234/v1"
        assert server._llm_configured(bare) is True
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v
    # /api/state surfaces the setup status for the UI
    with server.app.test_client() as c:
        st = c.get("/api/state").get_json()
        assert "llm_setup" in st["models"]
        assert st["models"]["llm_setup"]["phase"] == server.llm_setup.status()["phase"]
    print("  OK")


if __name__ == "__main__":
    for fn in (test_platform_assets, test_release_parsing,
               test_download_verify_extract, test_discovery,
               test_gguf_selection, test_hf_mirror_and_xet_default,
               test_os_trust_store, test_tier_gguf_registry,
               test_bring_up_paths, test_server_wiring):
        fn()
    print("\nAll llm_setup tests passed.")
