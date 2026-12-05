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
"""LLM slot auto-setup: never skip, always bring a model.

A local meeting assistant that quietly loses its summarizer/translator
because "no OpenAI-compatible server answered on :1234" is a broken
assistant. When nothing is configured (--summary-url/--llm-url/
--llm-launch + their env aliases) and nothing is discovered on the usual
local ports, server.py calls bring_up() on this module, which:

  1. discovers an already-running server (LM Studio :1234, Ollama :11434,
     llama.cpp :8080/:8081) and adopts it; otherwise
  2. installs the official prebuilt llama.cpp runtime for this platform
     (GitHub releases, MIT-licensed, sha256-verified against the asset
     digest) into ~/.cache/seconded/llama/<tag>/, reusing any existing
     install or a llama-server already on PATH;
  3. downloads the active tier's GGUF (tiers.py llm slot .gguf field,
     Apache-2.0) via huggingface_hub into ~/.cache/seconded/models/llm/;
  4. launches a resident llama-server (translator.launch_llama_server)
     and hands the caller the endpoint to configure_llm() at.

Everything reports progress through progress(msg) and STATUS (visible in
GET /api/state). Disable the whole path with --llm-install off / env
SECONDED_LLM_INSTALL — the slot then behaves like before: configured
endpoint or a clear refusal. Network: GitHub API + one GitHub release
asset + Hugging Face, first run only (the rest of Seconded stays offline).

Manual run for testing:  python llm_setup.py [--tier balanced] [--port 8081]
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import sys
import tarfile
import tempfile
import threading
import zipfile

import requests

log = logging.getLogger("llm_setup")

#: alias llama-server advertises for the model we launch (matches --llm-launch)
MODEL_ALIAS = "seconded-llm"

#: where runtimes and GGUFs live (same caches tree as the ASR/TTS models)
CACHE_ROOT = os.environ.get("SECONDED_CACHE_DIR") or os.path.expanduser(
    "~/.cache/seconded")
LLAMA_ROOT = os.path.join(CACHE_ROOT, "llama")
LLM_MODEL_DIR = os.path.join(CACHE_ROOT, "models", "llm")

_GITHUB_API = "https://api.github.com/repos/ggml-org/llama.cpp/releases"

#: Hugging Face base URL — respects HF_ENDPOINT so restricted networks can
#: point every download at a mirror (e.g. https://hf-mirror.com). Read at
#: import; matches what huggingface_hub itself does.
HF_BASE = (os.environ.get("HF_ENDPOINT") or "https://huggingface.co").rstrip("/")

#: Xet (hf_xet), huggingface_hub's default high-throughput backend, streams
#: from extra hosts (cas-server.xethub.hf.co …) that corporate/firewalled
#: networks often black-hole — the download then silently retries forever.
#: The classic CDN path is proxy-friendly and single-host, so it is the
#: default here; users who want Xet can export HF_HUB_DISABLE_XET=0.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

#: OpenAI-compatible local servers worth probing before installing anything,
#: mirrored from the `seconded` wizard's candidate list in cli.py
CANDIDATES = [
    ("127.0.0.1", 1234, "LM Studio"),
    ("127.0.0.1", 11434, "Ollama"),
    ("127.0.0.1", 8080, "LLM server (:8080)"),
    ("127.0.0.1", 8081, "llama-server"),
]

#: True once requests/huggingface_hub HTTPS verifies against the operating
#: system's certificate store (set by use_os_trust_store)
OS_TRUST_STORE = False


def use_os_trust_store() -> None:
    """Verify downloads against the OS trust store instead of certifi.

    Corporate/school networks commonly re-sign TLS with their own root CA.
    The OS — browsers, Python's stdlib — trusts it; the static certifi bundle
    bundled with `requests` never will, so model downloads die with
    "SSL: CERTIFICATE_VERIFY_FAILED … self-signed certificate in certificate
    chain" while the browser works fine (Windows bug report, 2026-12).
    `truststore` hands the OS store — Windows root CAs included — to urllib3,
    the TLS layer under requests + huggingface_hub. Only urllib3's context
    factory is patched, deliberately: truststore's own inject_into_ssl() also
    swallows server-side contexts and CA pinning, which would break Seconded
    serving its own HTTPS certificate. An explicit REQUESTS_CA_BUNDLE /
    SSL_CERT_FILE always wins; without truststore installed this is a no-op.
    """
    global OS_TRUST_STORE
    if OS_TRUST_STORE:
        return
    if os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("SSL_CERT_FILE"):
        return                            # user chose a CA bundle; respect it
    try:
        import ssl

        import truststore
        import urllib3.connection
        import urllib3.util.ssl_
    except ImportError:
        return

    def _os_context(ssl_version=None, cert_reqs=None, options=None,
                    ciphers=None, *args, **kwargs):
        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        if cert_reqs is not None:
            if cert_reqs == ssl.CERT_NONE:      # mirror stdlib+urllib3 rules
                ctx.check_hostname = False
            ctx.verify_mode = cert_reqs         # honors CERT_NONE (raw pins)
        return ctx

    # both module namespaces import the factory by name; patch every alias
    urllib3.util.ssl_.create_urllib3_context = _os_context
    urllib3.connection.create_urllib3_context = _os_context
    OS_TRUST_STORE = True
    log.info("HTTPS downloads verify against the OS certificate store "
             "(truststore) — corporate TLS interception stays a trusted path")


use_os_trust_store()


def _net_hint(err) -> str:
    """Actionable 'how to fix' tail for a download failure, tuned to the error."""
    if "certificate" in str(err).lower():
        return ("TLS verification failed — typical on networks that re-sign "
                "HTTPS (corporate proxy): rerun setup or `pip install "
                "truststore` so Seconded can verify against the OS "
                "certificate store, or export SSL_CERT_FILE=<corporate-ca.pem>"
                " (docs/TROUBLESHOOTING.md)")
    return ("if this network cannot reach huggingface.co/github.com: behind "
            "a proxy? export HTTPS_PROXY=…; huggingface.co blocked? export "
            "HF_ENDPOINT=https://hf-mirror.com and start again "
            "(docs/TROUBLESHOOTING.md)")


_STATUS_LOCK = threading.Lock()
STATUS = {
    "phase": "idle",   # idle|discovering|installing-runtime|downloading-model
                       # |starting|ready|found|failed|off
    "detail": "",
    "endpoint": None,
    "model": None,
    "error": None,
}

#: phases where setup is still working (UI/translation-lane messaging)
BUSY_PHASES = ("discovering", "installing-runtime", "downloading-model",
               "starting")


def status() -> dict:
    with _STATUS_LOCK:
        return dict(STATUS)


def _set(phase: str, detail: str = "", **fields):
    with _STATUS_LOCK:
        STATUS["phase"] = phase
        STATUS["detail"] = detail
        for k, v in fields.items():
            STATUS[k] = v
    return STATUS["phase"]


def mark_off():
    _set("off", "auto-setup disabled (--llm-install off)")


def mark_failed(err) -> None:
    _set("failed", str(err), error=str(err))


def chat_url(base: str) -> str:
    """Normalize any base/chat URL to the chat-completions endpoint."""
    base = base.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if not base.endswith("/v1"):
        base += "/v1"
    return base + "/chat/completions"


# ---------------------------------------------------------------- discovery

def _probe(host: str, port: int, timeout: float):
    """(ok, model ids) for one OpenAI-compatible candidate endpoint."""
    try:
        r = requests.get(f"http://{host}:{port}/v1/models", timeout=timeout)
        if r.status_code != 200:
            return False, []
        data = r.json()
        ids = [m.get("id") or m.get("name")
               for m in data.get("data", []) if isinstance(m, dict)]
        return True, [i for i in ids if i]
    except Exception:
        return False, []


def discover(timeout: float = 1.5, candidates=None):
    """First running local OpenAI-compatible server, or None.

    {"url": <chat-completions url>, "model": <id or "local-model">, "label"} —
    model falls back to summarize's wildcard default when the server lists
    nothing loaded yet (LM Studio accepts it; a model just needs to be
    loaded before use, which the translation probe reports)."""
    for host, port, label in (candidates or CANDIDATES):
        ok, models = _probe(host, port, timeout)
        if ok:
            return {"url": chat_url(f"http://{host}:{port}/v1"),
                    "model": models[0] if models else "local-model",
                    "label": f"{label} at {host}:{port}"
                             + (f" ({', '.join(models[:3])})" if models
                                else ", no model loaded yet")}
    return None


# ---------------------------------------------------------------- runtime

def _platform_asset(system: str = None, machine: str = None) -> tuple[str, str]:
    """(asset platform token, archive kind) for this machine, matching the
    llama.cpp nightly release asset names llama-<tag>-bin-<token>.<kind>.
    (system, machine) are injectable for tests.)"""
    system = system or sys.platform
    machine = (machine or platform.machine() or "").lower()
    if system == "darwin":
        return ("macos-arm64" if machine == "arm64" else "macos-x64",
                "tar.gz")
    if system == "win32":
        return ("win-cpu-arm64" if machine in ("arm64", "aarch64")
                else "win-cpu-x64"), "zip"
    if system.startswith("linux") or system == "freebsd":
        return ("ubuntu-arm64" if machine in ("arm64", "aarch64")
                else "ubuntu-x64"), "tar.gz"
    raise RuntimeError(f"no prebuilt llama.cpp runtime for {system}/{machine}"
                       " — install llama-server yourself or point "
                       "SECONDED_LLM_URL at an existing server")


def _gh_api(path: str) -> dict:
    r = requests.get(f"{_GITHUB_API}{path}", timeout=15, headers={
        "User-Agent": "seconded-llm-setup", "Accept": "application/vnd.github+json"})
    if r.status_code in (403, 429):
        raise RuntimeError("GitHub API rate limit hit — retry later or "
                           "install llama-server from https://ggml.ai/llama.cpp")
    r.raise_for_status()
    return r.json()


def _nightly_tag(release: dict) -> str:
    """llama.cpp's *versioned* latest release carries no platform binaries;
    its body links the matching nightly build (bNNNN) that does."""
    m = re.search(r"Nightly build:.*?\[(b\d+)\]", release.get("body") or "")
    return m.group(1) if m else release["tag_name"]


def _pick_asset(release: dict):
    """(asset dict, download url, sha256 hex or None) for this platform."""
    token, kind = _platform_asset()
    want = f"bin-{token}.{kind}"
    for a in release.get("assets", []):
        if a.get("name", "").endswith(want):
            digest = (a.get("digest") or "").removeprefix("sha256:")
            return a, a["browser_download_url"], digest or None
    raise RuntimeError(f"release {release.get('tag_name')} has no {want} asset")


def _download(url: str, dest: str, sha256: str = None, progress=None):
    with requests.get(url, stream=True, timeout=(15, 120)) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        done = 0
        h = hashlib.sha256()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if progress and total and (done & ((1 << 24) - 1)) < (1 << 20):
                    progress(f"{done // 1048576}/{total // 1048576} MB")
    if sha256 and h.hexdigest() != sha256:
        os.remove(dest)
        raise RuntimeError(f"download failed sha256 verification: {url}")
    return dest


def _extract(archive: str, kind: str, into: str) -> str:
    """Extract, then return the llama-server binary path inside."""
    if kind == "zip":
        with zipfile.ZipFile(archive) as z:
            z.extractall(into)
    else:
        with tarfile.open(archive, "r:gz") as t:
            try:
                t.extractall(into, filter="data")
            except TypeError:      # old tarfile without the filter kwarg
                t.extractall(into)
    exe = "llama-server.exe" if os.name == "nt" else "llama-server"
    for root, _dirs, files in os.walk(into):
        if exe in files:
            path = os.path.join(root, exe)
            os.chmod(path, 0o755)  # zip entries / tar modes can lose +x
            return path
    raise RuntimeError(f"llama-server not found inside {archive}")


def runtime_binary() -> str | None:
    """Already-installed managed runtime, or a llama-server on PATH."""
    versioned = os.path.join(LLAMA_ROOT, "VERSION")
    if os.path.isfile(versioned):
        with open(versioned) as f:
            tag = f.read().strip()
        exe = "llama-server.exe" if os.name == "nt" else "llama-server"
        path = os.path.join(LLAMA_ROOT, tag, exe)
        if os.path.isfile(path):
            return path
        for root, _d, files in os.walk(os.path.join(LLAMA_ROOT, tag)):
            if exe in files:
                return os.path.join(root, exe)
    return shutil.which("llama-server")


def install_runtime(progress=None) -> str:
    """Fetch + verify + unpack the official llama.cpp nightly for this
    platform. Returns the llama-server path. Cached in LLAMA_ROOT."""
    existing = runtime_binary()
    if existing:
        return existing
    _set("installing-runtime", "querying GitHub for the latest llama.cpp build")
    try:
        latest = _gh_api("/latest")
        tag = _nightly_tag(latest)
        release = latest if tag == latest.get("tag_name") else _gh_api(
            f"/tags/{tag}")
        asset, url, digest = _pick_asset(release)
    except OSError as e:  # requests errors subclass OSError, as do builtins
        raise RuntimeError(
            "could not reach api.github.com to look up the llama.cpp runtime"
            f": {e} — {_net_hint(e)}") from e
    kind = "zip" if url.endswith(".zip") else "tar.gz"
    into = os.path.join(LLAMA_ROOT, tag)
    os.makedirs(into, exist_ok=True)
    tmpdir = tempfile.mkdtemp(dir=CACHE_ROOT if os.path.isdir(CACHE_ROOT)
                              else None)
    archive = os.path.join(tmpdir, os.path.basename(url))
    try:
        if progress:
            progress(f"downloading llama.cpp {tag} "
                     f"({int(asset.get('size', 0)) // 1048576} MB, MIT-licensed)")
        try:
            _download(url, archive, digest, progress)
        except OSError as e:
            raise RuntimeError(
                "could not download the llama.cpp runtime from github.com: "
                f"{e} — {_net_hint(e)}") from e
        binary = _extract(archive, kind, into)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    with open(os.path.join(LLAMA_ROOT, "VERSION"), "w") as f:
        f.write(tag)
    log.info("llama.cpp runtime %s installed at %s", tag, binary)
    return binary


# ---------------------------------------------------------------- GGUF

def model_path(repo: str, filename: str) -> str:
    return os.path.join(LLM_MODEL_DIR, filename)


def _pick_gguf_file(repo: str, wanted: str) -> str:
    """`wanted` exists in the repo, else the first single-file Q4_K_M/Q4_K_S
    .gguf (community repos name quants differently; shards can't be
    single-file-downloaded usefully)."""
    try:
        tree = requests.get(
            f"{HF_BASE}/api/models/{repo}/tree/main",
            timeout=15, headers={"User-Agent": "seconded-llm-setup"}).json()
        names = [e["path"] for e in tree
                 if isinstance(e, dict) and e.get("path", "").endswith(".gguf")
                 and not os.path.basename(e["path"]).startswith("mmproj")
                 and "-of-" not in e["path"]]
    except Exception:
        return wanted
    if wanted in names:
        return wanted
    for pref in ("Q4_K_M", "Q4_K_S", "Q4_0"):
        for n in names:
            if pref in n:
                log.warning("repo %s has no %s; using %s instead",
                            repo, wanted, n)
                return n
    return wanted


def fetch_model(repo: str, filename: str, progress=None,
                approx_mb: int = None) -> str:
    """Download one GGUF (or reuse the cached copy). Returns the path."""
    filename = _pick_gguf_file(repo, filename)
    dest = model_path(repo, filename)
    if os.path.isfile(dest) and os.path.getsize(dest) > 0:
        return dest
    _set("downloading-model", f"{repo} · {filename} (first run only)")
    if progress:
        size = f" (~{approx_mb} MB, first run only)" if approx_mb else ""
        progress(f"downloading {filename} from {repo}{size}")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    try:
        from huggingface_hub import hf_hub_download
        path = hf_hub_download(repo_id=repo, filename=filename,
                               local_dir=os.path.dirname(dest))
    except ImportError as e:
        raise RuntimeError(
            "huggingface_hub is required to fetch the tier LLM; run "
            "`pip install huggingface_hub` or point SUMMARY_API_URL at an "
            "existing server") from e
    except Exception as e:
        raise RuntimeError(
            f"could not download {repo}/{filename}: {e} — {_net_hint(e)}") \
            from e
    if os.path.abspath(path) != os.path.abspath(dest):
        shutil.move(path, dest)
    return dest


# ---------------------------------------------------------------- orchestration

def tier_gguf(tier_id: str) -> dict:
    """{repo, file, approx_mb} of the tier's llm slot GGUF; clear error when
    the registry entry is not fetchable (should mean: tiers.py bug)."""
    import tiers
    slot = tiers.bundle(tier_id)["slots"]["llm"]
    g = slot.get("gguf")
    if not g or not g.get("repo") or not g.get("file"):
        raise RuntimeError(f"tier {tier_id!r} has no fetchable llm GGUF in "
                           "tiers.py — set SECONDED_LLM_URL or --llm-launch")
    return {"repo": g["repo"], "file": g["file"],
            "approx_mb": slot.get("approx_mb")}


def disk_ok(need_mb: int) -> bool:
    root = CACHE_ROOT if os.path.isdir(CACHE_ROOT) else os.path.expanduser("~")
    try:
        free_mb = shutil.disk_usage(root).free / 1e6
    except OSError:
        return True
    return free_mb > need_mb + 400


def bring_up(tier_id: str, port: int = 8081, progress=None,
             launcher=None) -> dict:
    """Never-skip path for the LLM slot. Returns
    {"kind": "found"|"installed", "url", "model", "label", "proc"}.
    Raises RuntimeError with an actionable message on failure."""
    progress = progress or (lambda m: log.info("%s", m))
    _set("discovering", "probing local OpenAI-compatible servers")
    found = discover()
    if found:
        _set("found", found["label"], endpoint=found["url"],
             model=found["model"])
        progress(f"found {found['label']} — using it")
        return {"kind": "found", "proc": None, **found}

    import tiers
    gguf = tier_gguf(tier_id)
    need = (gguf.get("approx_mb") or 2000) + 80
    if not disk_ok(need):
        raise RuntimeError(
            f"not enough disk space under {CACHE_ROOT} for the tier LLM "
            f"(~{need} MB needed) — free space, or point SUMMARY_API_URL "
            "at an existing server and retry")
    binary = install_runtime(progress)
    path = fetch_model(gguf["repo"], gguf["file"], progress,
                       approx_mb=gguf.get("approx_mb"))
    used = os.path.basename(path)

    _set("starting", f"llama-server :{port} ({used})")
    progress(f"starting llama-server on :{port} with {used} "
             f"(model load can take a minute)")
    if launcher is None:
        from translator import launch_llama_server
        launcher = launch_llama_server
    try:
        proc, url = launcher(path, port=port, model_name=MODEL_ALIAS,
                             binary=binary, ready_timeout=600)
    except Exception as e:
        raise RuntimeError(f"managed llama-server failed to start: {e}") from e
    label = (f"managed llama-server :{port} + "
             f"{tiers.bundle(tier_id)['label']} LLM ({used})")
    _set("ready", label, endpoint=url, model=MODEL_ALIAS)
    return {"kind": "installed", "proc": proc, "url": url,
            "model": MODEL_ALIAS, "label": label}


def main(argv=None) -> int:
    import argparse
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)-10s %(message)s")
    ap = argparse.ArgumentParser(prog="llm_setup",
                                 description="bring up Seconded's LLM slot")
    ap.add_argument("--tier", default=None,
                    help="tier id (default: auto-detected)")
    ap.add_argument("--port", type=int, default=8081)
    args = ap.parse_args(argv)
    import tiers
    tier = args.tier or tiers.auto_tier(tiers.detect_hardware())
    res = bring_up(tier, port=args.port,
                   progress=lambda m: print(f"[llm-setup] {m}"))
    print(json.dumps({k: v for k, v in res.items() if k != "proc"}, indent=2))
    if res["proc"]:
        print("running — Ctrl-C to stop")
        try:
            res["proc"].wait()
        except KeyboardInterrupt:
            res["proc"].terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
