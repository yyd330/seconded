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

"""`seconded` — interactive launcher, config profiles, and doctor.

Stdlib only on purpose: this runs BEFORE the heavy dependencies are
installed (bootstrap wrapper: ./seconded → setup.sh → here), and `doctor`
must be able to *diagnose* a broken install, not crash on it.

    seconded                 same as `seconded launch`
    seconded launch          start the server; first run runs a guided setup,
                             later runs reuse the saved profile (or reconfigure)
    seconded launch -d       same, in the background (logs + pidfile)
    seconded stop            stop a background server
    seconded status          is it running? which URLs?
    seconded doctor          "why won't it work" — one table of checks

Profiles are plain JSON under ~/.config/seconded/profiles/ and compile to
plain server.py flags — server.py keeps a single source of configuration.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

__version__ = "1.0.0"

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
SERVER_PY = os.path.join(REPO_DIR, "server.py")
DEFAULT_PROFILE = "default"
DEFAULT_PORT = 8765
DEFAULT_HTTPS_PORT = 8766

# ------------------------------------------------------------------ styling

def _use_color() -> bool:
    return (sys.stdout.isatty() and not os.environ.get("NO_COLOR")
            and os.environ.get("TERM") != "dumb")


_COLOR = _use_color()


def c(code: str, s: str) -> str:
    return f"\033[{code}m{s}\033[0m" if _COLOR else s


def ok(s):    return c("32", "✓ " + s)
def warn(s):  return c("33", "⚠ " + s)
def fail(s):  return c("31", "✗ " + s)
def info(s):  return c("36", "· " + s)
def head(s):  return c("1", s)
def dim(s):   return c("2", s)


def ask(text: str, default: str = None, tty_only: bool = True) -> str:
    """Line prompt. Non-TTY (CI, piped) falls back to the default so the
    CLI stays scriptable, and EOF (closed pipe) also means 'keep default';
    Ctrl-C is NOT swallowed — it cancels the wizard (exit 130)."""
    if default is not None:
        text = f"{text} [{default}] "
    else:
        text = text + " "
    if tty_only and not sys.stdin.isatty():
        print(text + dim("(non-interactive: using default)"))
        return default if default is not None else ""
    try:
        val = input(text).strip()
    except EOFError:               # closed pipe (scripted run): keep defaults
        print()
        return default if default is not None else ""
    # NOTE: KeyboardInterrupt deliberately propagates — Ctrl-C means
    # "cancel the wizard", not "answer with the default" (main() exits 130).
    return val or (default if default is not None else "")


def ask_yes(text: str, default: bool = True) -> bool:
    suffix = "Y/n" if default else "y/N"
    val = ask(f"{text} ({suffix})").lower()
    if not val:
        return default
    return val in ("y", "yes")


# ----------------------------------------------------------------- storage

def config_dir() -> str:
    if os.environ.get("SECONDED_HOME"):
        return os.environ["SECONDED_HOME"]
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "seconded")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME")
                        or os.path.join(os.path.expanduser("~"), ".config"), "seconded")


def state_dir() -> str:
    if os.environ.get("SECONDED_HOME"):
        return os.environ["SECONDED_HOME"]
    if os.name == "nt":
        return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "seconded")
    return os.path.join(os.environ.get("XDG_STATE_HOME")
                        or os.path.join(os.path.expanduser("~"), ".local", "share"), "seconded")


def profiles_dir() -> str:
    return os.path.join(config_dir(), "profiles")


def profile_path(name: str) -> str:
    # profile names come from the command line — never let one walk the path
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name or ""):
        raise SystemExit(f"invalid profile name {name!r} — use letters, digits, . _ -")
    return os.path.join(profiles_dir(), f"{name}.json")


def list_profiles() -> "list[str]":
    try:
        return sorted(f[:-5] for f in os.listdir(profiles_dir()) if f.endswith(".json"))
    except FileNotFoundError:
        return []


def load_profile(name: str) -> "dict | None":
    try:
        with open(profile_path(name)) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def save_profile(p: dict) -> str:
    d = profiles_dir()
    os.makedirs(d, exist_ok=True)
    path = profile_path(p.get("name") or DEFAULT_PROFILE)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=os.path.basename(path) + ".",
                               suffix=".tmp")     # unique: no .tmp collisions
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(p, f, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        os.chmod(path, 0o600)        # may contain an auth token (no-op on Windows)
    except OSError:
        pass
    return path


def pidfile() -> str:
    return os.path.join(state_dir(), "seconded.pid")


def logfile() -> str:
    return os.path.join(state_dir(), "server.log")


# ------------------------------------------------------------------- misc

def lan_ip() -> str:
    """Source address the kernel would use for an off-box packet (no traffic)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def port_free(port: int) -> bool:
    """Bind-alone lies on macOS (SO_REUSEADDR lets you rebind a live
    listener), so a port is busy iff something actually accepts connections."""
    return not port_open(port)


def ask_port(label: str, default: int, avoid=()) -> int:
    """Port prompt that can never dead-loop: on a busy port, interactive
    users retry, scripted runs slide to the next free port. `avoid` holds
    ports already claimed by this same profile (http vs https)."""
    while True:
        v = ask(label, str(default))
        if v.isdigit() and int(v) not in avoid and port_free(int(v)):
            return int(v)
        if not sys.stdin.isatty():
            taken = set(avoid)
            start = int(v) if v.isdigit() else default
            cand = next((n for n in range(start, start + 100)
                         if n not in taken and port_free(n)), None)
            if cand:
                print(info(f"port {v} busy — using the next free port {cand}"))
                return cand
        if v.isdigit():
            print(warn(f"port {v} is already in use — pick another (or stop the other program)"))
        else:
            print(warn("enter a number"))


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        s = socket.create_connection((host, port), timeout=0.4)
        s.close()
        return True
    except OSError:
        return False


def http_get(url: str, timeout: float = 2.0):
    req = urllib.request.Request(url, headers={"User-Agent": "seconded-cli"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def running_pid() -> "int | None":
    try:
        with open(pidfile()) as f:
            pid = int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return None
    try:
        os.kill(pid, 0)
        return pid
    except (OSError, ProcessLookupError):
        return None


def probe_llm(base_url: str, timeout: float = 1.5) -> "list[str] | None":
    """Model ids from an OpenAI-compatible server's /models, or None if absent.
    Accepts either the /v1 base or a full /v1/chat/completions URL."""
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    if not base.endswith("/v1"):
        base += "/v1"
    try:
        status, body = http_get(base + "/models", timeout=timeout)
        if status != 200:
            return None
        data = json.loads(body)
        ids = [m.get("id") or m.get("name") for m in data.get("data", [])]
        return [i for i in ids if i]
    except Exception:
        return None


LLM_CANDIDATES = [
    ("http://127.0.0.1:1234/v1", "LM Studio"),
    ("http://127.0.0.1:11434/v1", "Ollama"),
    ("http://127.0.0.1:8080/v1", "LM Studio (old default port)"),
    ("http://127.0.0.1:8081/v1", "llama-server"),
]


def detect_llms() -> "list[dict]":
    found = []
    for url, label in LLM_CANDIDATES:
        models = probe_llm(url)
        if models is not None:
            found.append({"url": url, "label": label, "models": models})
    return found


def chat_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if not base.endswith("/v1"):
        base += "/v1"
    return base + "/chat/completions"


def tier_llm_note(tier: str = "auto") -> str:
    """Human size hint for the auto-installed LLM of the *chosen* tier
    ("auto"/"off" resolve to the hardware suggestion)."""
    try:
        import tiers
        if tier not in tiers.TIER_ORDER:
            tier = tiers.auto_tier(tiers.detect_hardware())
        mb = tiers.bundle(tier)["slots"]["llm"].get("approx_mb") or 0
        return f"~{mb / 1000:.1f} GB, tier {tier}"
    except Exception:
        return "~1.3–5.7 GB by tier"


def hardware_line() -> str:
    try:
        import tiers
        hw = tiers.detect_hardware()
        tier = tiers.auto_tier(hw)
        gpu = {"apple": "Apple GPU", "nvidia": "NVIDIA GPU"}.get(hw.get("gpu"), "no discrete GPU")
        mem = hw.get("mem_gb")
        mem_s = f"{mem:.0f} GB RAM" if mem else "RAM unknown"
        return (f"{hw.get('cores', '?')}-core CPU, {mem_s}, {gpu} "
                f"→ recommended model tier: {head(tier)}"), tier
    except Exception:
        return "hardware detection unavailable — defaulting to tier 'balanced'", "auto"


# ------------------------------------------------------------------ wizard

def wizard(name: str = DEFAULT_PROFILE) -> dict:
    print(head("\nSeconded setup") + dim("  (press Enter to keep the shown default)\n"))

    hw_line, tier_guess = hardware_line()
    print(info(hw_line))
    tier = None
    while tier not in ("auto", "off", "minimum", "balanced", "best"):
        tier = ask("Model tier (auto/minimum/balanced/best/off)", tier_guess)
    print()

    port = ask_port("HTTP port (the web UI)", DEFAULT_PORT)

    print(info("Everything runs on plain HTTP: uploads, downloads, summaries — "
               "even the mic on THIS computer (browsers treat localhost as "
               "secure). HTTPS is only needed to use the mic from OTHER devices."))
    mk = shutil.which("mkcert")
    if mk:
        print(info("mkcert found — an HTTPS certificate would be trusted "
                   "automatically on devices that install /rootca."))
    else:
        print(info("mkcert not found — HTTPS would use a self-signed "
                   "certificate: each device accepts the warning once. "
                   "`brew install mkcert` (macOS) / `winget install mkcert` "
                   "(Windows) makes it prettier."))
    https_port = None
    if ask_yes("Also serve HTTPS (mic capture on other devices)?", False):
        https_port = ask_port("HTTPS port", DEFAULT_HTTPS_PORT, avoid={port})
    print()

    # ---- LLM (summary + translation) ----
    print(info("Looking for a local LLM (LM Studio / Ollama / llama-server)…"))
    found = detect_llms()
    llm = None
    if found:
        for i, f in enumerate(found, 1):
            models = ", ".join(f["models"][:4]) + ("…" if len(f["models"]) > 4 else "")
            print(f"  {i}. {head(f['label'])} at {f['url']}  {dim('(' + (models or 'no models loaded') + ')')}")
        print("  m. enter URL manually     n. none / configure later")
        choice = ask("Use which?", "1").lower()
        if choice.isdigit() and 1 <= int(choice) <= len(found):
            f = found[int(choice) - 1]
            model = f["models"][0] if f["models"] else ask("Model name on that server", "local-model")
            if f["models"] and not ask_yes(f"Use model {head(model)}?", True):
                model = ask("Model name on that server", model)
            llm = {"url": chat_url(f["url"]), "model": model}
        elif choice == "n":
            llm = None
        else:
            llm = wizard_llm_manual()
    else:
        print(info("none found on the usual ports (1234 LM Studio, 11434 Ollama, "
                   "8080/8081 llama-server)."))
        if ask_yes("Start LM Studio or Ollama and scan again?", False):
            found = detect_llms()
            if found:
                f = found[0]
                model = f["models"][0] if f["models"] else "local-model"
                llm = {"url": chat_url(f["url"]), "model": model}
                print(ok(f"found {f['label']} — using model {model}"))
        if llm is None and ask_yes("Enter an LLM URL manually?", True):
            llm = wizard_llm_manual()

    llm_auto = True
    if llm is None:
        # the never-skip path: instead of silently shipping an assistant
        # without its summarizer, offer to bring our own llama.cpp + model
        print(info("no LLM endpoint configured."))
        llm_auto = ask_yes(
            f"Let Seconded bring its own? First launch installs llama.cpp + "
            f"a local LLM ({tier_llm_note(tier)}) — one-time "
            "download, nothing leaves the machine afterwards.", True)
        if not llm_auto:
            print(warn("no LLM — summaries and translation stay disabled "
                       "until you reconfigure (seconded launch --reconfigure)."))

    # ---- auth ----
    print()
    token = None
    lan = lan_ip()
    net_note = dim(f" (people on your LAN can reach http://{lan}:{port})")
    if ask_yes(f"Protect the web UI with an access token?{net_note}", False):
        token = secrets.token_urlsafe(12)
        print(ok(f"access token: {head(token)}  — you'll enter it once per device"))

    p = {"name": name, "tier": tier, "port": port, "https_port": https_port,
         "llm": llm, "llm_auto": llm_auto, "token": token}
    path = save_profile(p)
    print(ok(f"profile saved to {path}"))
    return p


def wizard_llm_manual() -> "dict | None":
    url = ask("Chat-completions base URL", "http://127.0.0.1:1234/v1")
    models = probe_llm(url)
    if models:
        print(info("models on that server: " + ", ".join(models[:8])))
        model = ask("Model name", models[0])
    else:
        print(warn("couldn't reach /models there — saving anyway "
                   "(run `seconded doctor` to debug)"))
        model = ask("Model name", "local-model")
    return {"url": chat_url(url), "model": model}


# ------------------------------------------------------------- server args

def server_args(p: dict) -> "list[str]":
    """Compile a profile into server.py flags — the only place that knows both."""
    args = ["--port", str(p.get("port", DEFAULT_PORT)),
            "--tier", p.get("tier") or "auto"]
    if p.get("https_port"):
        args += ["--https-port", str(p["https_port"])]
    llm = p.get("llm") or {}
    if llm.get("url"):
        args += ["--summary-url", llm["url"], "--summary-model", llm.get("model", "local-model"),
                 "--llm-url", llm["url"], "--llm-model", llm.get("model", "local-model")]
    elif p.get("llm_auto") is False:
        args += ["--llm-install", "off"]
    if p.get("token"):
        args += ["--auth-token", p["token"]]
    return args


def print_urls(p: dict, when: str = "open"):
    port = p.get("port", DEFAULT_PORT)
    tok = f"?token={p['token']}" if p.get("token") else ""
    print(f"\n  This computer : http://localhost:{port}{tok}")
    if p.get("https_port"):
        print(f"  Other devices : {head('https://' + lan_ip() + ':' + str(p['https_port']) + '/')}")
        print(dim(f"                    (mic capture needs HTTPS; one device at a "
                  f"time — {when} the {f'http://localhost:{port}'} page here too)"))
    else:
        print(dim(f"                    (mic on THIS machine works right here; "
                  f"mic on other devices needs HTTPS — enable with: seconded "
                  f"launch --reconfigure, or just upload from them)"))


# ------------------------------------------------------------------ launch

def do_launch(argv) -> int:
    ap = argparse.ArgumentParser(prog="seconded launch", parents=[_COMMON],
                                 description="start the Seconded server "
                                             "(guided setup on first run)")
    ap.add_argument("-d", "--background", action="store_true",
                    help="run detached; logs to the file shown by `seconded status`")
    ap.add_argument("--reconfigure", action="store_true",
                    help="run the setup wizard even though a profile exists")
    ap.add_argument("--new", metavar="NAME",
                    help="create a new profile NAME instead of reusing the current one")
    args = ap.parse_args(argv)

    name = args.profile or DEFAULT_PROFILE
    p = None if (args.reconfigure or args.new) else load_profile(name)
    if args.new:
        name = args.new
        if load_profile(name):
            print(warn(f"profile '{name}' already exists — reconfiguring it"))
    if p is None and args.yes:
        # scriptable escape hatch: --yes without a profile = plain defaults
        p = {"name": name, "tier": "auto", "port": DEFAULT_PORT,
             "https_port": None, "llm": None, "token": None}
        found = detect_llms()
        if found:
            p["llm"] = {"url": chat_url(found[0]["url"]),
                        "model": found[0]["models"][0] if found[0]["models"] else "local-model"}
        print(info(f"--yes: starting with defaults ({head(p['tier'])} tier, "
                   f"LLM: {p['llm']['url'] if p['llm'] else 'none'})"))

    if p is None:
        p = wizard(name)
    else:
        summary = (f"profile '{name}': tier {p.get('tier')} · http :{p.get('port')}"
                   + (f" · https :{p['https_port']}" if p.get("https_port") else " · https off")
                   + (f" · LLM {p['llm']['model']} @ {p['llm']['url']}"
                      if p.get("llm") else " · no LLM"))
        print(info(summary))
        if running_pid() or port_open(p.get("port", DEFAULT_PORT)):
            print(warn("a server already seems to be running — `seconded stop` first "
                       "(or `seconded status`)."))
            return 1
        if sys.stdin.isatty() and not args.yes:
            choice = ask("Enter = start · r = reconfigure · e = edit profile · p = another profile", "start").lower()
            if choice in ("r", "reconfigure"):
                p = wizard(name)
            elif choice in ("e", "edit"):
                path = profile_path(name)
                editor = os.environ.get("EDITOR") or ("notepad" if os.name == "nt" else "nano")
                print(dim(f"opening {editor} {path} — start again after saving"))
                subprocess.call([editor, path])
                return 0
            elif choice in ("p", "profile", "profiles"):
                names = list_profiles()
                for i, n in enumerate(names, 1):
                    print(f"  {i}. {n}")
                v = ask("Which?", "1")
                if v.isdigit() and 1 <= int(v) <= len(names):
                    name = names[int(v) - 1]
                    p = load_profile(name)
        if not p:
            return 1

    cmd = [sys.executable, SERVER_PY] + server_args(p)
    os.makedirs(state_dir(), exist_ok=True)

    if running_pid():
        print(warn("another background server is running — `seconded stop` first."))
        return 1

    print(head(f"\nStarting Seconded ({'background' if args.background else 'press Ctrl+C to stop'})…"))
    print_urls(p, when="open")
    print()

    if args.background:
        logf = open(logfile(), "ab", buffering=0)
        popen_kw = {}
        if os.name == "nt":
            popen_kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED
        else:
            popen_kw["start_new_session"] = True
        proc = subprocess.Popen(cmd, cwd=REPO_DIR, stdout=logf, stderr=logf, **popen_kw)
        with open(pidfile(), "w") as f:
            f.write(str(proc.pid))
        # give it a moment so "started" really means "the port answered"
        for _ in range(30):
            if port_open(p.get("port", DEFAULT_PORT)):
                print(ok(f"server is up (pid {proc.pid}) — logs: {logfile()}"))
                return 0
            if proc.poll() is not None:
                print(fail(f"server exited immediately (code {proc.returncode}) — "
                           f"check {logfile()}, or run `seconded doctor`"))
                return 1
            time.sleep(0.5)
        print(warn(f"still booting (pid {proc.pid}; models may be downloading) — "
                   f"watch {logfile()}"))
        return 0

    # foreground: hand it the terminal, clean up the pidfile on the way out
    proc = subprocess.Popen(cmd, cwd=REPO_DIR)
    try:
        with open(pidfile(), "w") as f:
            f.write(str(proc.pid))
        while proc.poll() is None:
            time.sleep(0.3)
        return proc.returncode or 0
    except KeyboardInterrupt:
        print(dim("\nstopping…"))
        try:
            proc.terminate()
            for _ in range(40):
                if proc.poll() is not None:
                    break
                time.sleep(0.25)
            else:
                proc.kill()
        except OSError:
            pass
        return 0
    finally:
        try:
            if running_pid() == proc.pid or _pid_matches(proc.pid):
                os.unlink(pidfile())
        except OSError:
            pass


def _pid_matches(pid: int) -> bool:
    try:
        with open(pidfile()) as f:
            return int(f.read().strip()) == pid
    except (FileNotFoundError, ValueError):
        return False


def _bootout_launchd(label: str = "com.seconded.server"):
    """If the server runs under a launchd KeepAlive agent (macOS), plain
    kill/terminate just makes launchd respawn it — boot the agent out first
    so `seconded stop` really stops it. No-op when the agent isn't loaded."""
    if os.name != "posix" or not shutil.which("launchctl"):
        return
    try:
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


# -------------------------------------------------------- stop / status

def do_stop(argv) -> int:
    ap = argparse.ArgumentParser(prog="seconded stop", parents=[_COMMON])
    ap.parse_args(argv)          # only shared flags (-p/-y/-V) apply
    _bootout_launchd()
    pid = running_pid()
    if not pid:
        os.unlink(pidfile()) if os.path.exists(pidfile()) else None
        print(info("no background server is running. If a foreground one is open "
                   "in a terminal, press Ctrl+C there."))
        return 0
    try:
        if os.name == "nt":
            subprocess.call(["taskkill", "/PID", str(pid), "/T"])
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError as e:
        print(fail(f"could not signal pid {pid}: {e}"))
        return 1
    for _ in range(20):
        if not _pid_matches(pid) and not _pid_alive(pid):
            break
        time.sleep(0.25)
    try:
        os.unlink(pidfile())
    except OSError:
        pass
    print(ok(f"stopped (pid {pid})"))
    return 0


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def do_status(argv) -> int:
    ap = argparse.ArgumentParser(prog="seconded status", parents=[_COMMON])
    args = ap.parse_args(argv)
    p = load_profile(args.profile or DEFAULT_PROFILE) or \
        {"port": DEFAULT_PORT, "https_port": DEFAULT_HTTPS_PORT, "token": None}
    port = p.get("port", DEFAULT_PORT)
    pid = running_pid()
    answering = port_open(port)
    if pid and answering:
        print(ok(f"running in background — pid {pid}, http://localhost:{port}"))
    elif answering:
        print(ok(f"running (foreground somewhere) — http://localhost:{port}"))
    elif pid:
        print(warn(f"pid {pid} is alive but {port} isn't answering yet "
                   f"(first-run model download?) — logs: {logfile()}"))
    else:
        print(info("not running. Start it with `seconded launch` (add -d for background)."))
        return 1
    print(f"  logs   : {logfile()}")
    print(f"  profile: {profile_path(args.profile or DEFAULT_PROFILE)}")
    print_urls(p, when="and")
    return 0


# ------------------------------------------------------------------ doctor

class Check:
    def __init__(self, level, name, detail="", hint=""):
        self.level, self.name, self.detail, self.hint = level, name, detail, hint

    def render(self):
        mark = {"ok": ok, "warn": warn, "fail": fail, "info": info}[self.level]
        line = mark(self.name + (f": {self.detail}" if self.detail else ""))
        if self.hint:
            line += "\n    " + dim("→ " + self.hint)
        return line


def doctor_checks(p: "dict | None") -> "list[Check]":
    checks = []
    v = sys.version_info
    checks.append(Check("ok" if (3, 10) <= v < (3, 14) else "fail",
                        f"python {v.major}.{v.minor}.{v.micro}",
                        "" if (3, 10) <= v else "Seconded needs Python 3.10–3.13"
                        " (macOS: brew install python@3.12; Windows: winget install Python.Python.3.12)"))
    missing = []
    for pkg in ("flask", "requests", "numpy", "soundfile"):
        try:
            __import__(pkg)
        except ImportError:
            missing.append(pkg)
    if missing:
        checks.append(Check("fail", "python packages", f"missing: {', '.join(missing)}",
                            "run ./setup.sh (or setup.ps1), or: pip install -r requirements.txt"))
    else:
        checks.append(Check("ok", "python packages", "flask, requests, numpy, soundfile"))
    checks.append(Check("ok" if shutil.which("ffmpeg") else "warn", "ffmpeg",
                        shutil.which("ffmpeg") or "not on PATH",
                        "" if shutil.which("ffmpeg") else "needed to upload video/audio "
                        "(brew install ffmpeg / winget install ffmpeg / apt install ffmpeg)"))
    mk, ossl = shutil.which("mkcert"), shutil.which("openssl")
    https_port = (p or {}).get("https_port")
    if https_port:
        if mk:
            checks.append(Check("ok", "mkcert", "found — local CA cert available at /rootca"))
        elif ossl:
            checks.append(Check("info", "mkcert", "not found (openssl fallback)",
                                "install mkcert for warning-free HTTPS on every device"))
        elif importlib.util.find_spec("cryptography") is not None:
            checks.append(Check("info", "https cert",
                                "no mkcert/openssl — built-in self-signed cert will be used",
                                "install mkcert (brew/winget) to drop the per-device warning"))
        else:
            checks.append(Check("warn", "https cert",
                                "no mkcert/openssl and the cryptography package is missing",
                                "HTTPS degrades to HTTP-only (server still runs); "
                                "install mkcert or `pip install cryptography`"))
    else:
        checks.append(Check("info", "https", "off (the default) — plain HTTP runs "
                            f"everything, mic on this machine included "
                            f"(http://localhost:{(p or {}).get('port', DEFAULT_PORT)})",
                            "enable for mic capture on other devices: "
                            "seconded launch --reconfigure"))
    _line, tier = hardware_line()
    checks.append(Check("info", "hardware", f"recommended tier: {tier}"))
    llm = (p or {}).get("llm")
    if llm and llm.get("url"):
        models = probe_llm(llm["url"])
        if models is None:
            checks.append(Check("fail", "LLM", f"{llm['url']} not answering",
                                "start LM Studio/Ollama (server tab) or reconfigure: "
                                "seconded launch --reconfigure"))
        elif llm.get("model") and not any(m == llm["model"] for m in models):
            checks.append(Check("warn", "LLM", f"{llm['url']} is up but has no model "
                                f"named {llm['model']!r}", "loaded: " + ", ".join(models[:6])))
        else:
            checks.append(Check("ok", "LLM", f"{llm['url']} ({len(models)} model(s))"))
    else:
        found = detect_llms()
        if found:
            checks.append(Check("info", "LLM", "not configured, but reachable: " +
                                found[0]["label"], "seconded launch --reconfigure"))
        elif (p or {}).get("llm_auto") is False:
            checks.append(Check("warn", "LLM", "not configured, auto-install "
                                "opted out (llm_auto: false)",
                                "seconded launch --reconfigure to enable the "
                                "built-in llama.cpp + tier model setup"))
        else:
            checks.append(Check("info", "LLM", "not configured, none reachable "
                                "— the server will auto-set one up",
                                "first launch installs llama.cpp + the tier "
                                "model (--llm-install off to disable)"))
    port = (p or {}).get("port", DEFAULT_PORT)
    if running_pid():
        checks.append(Check("ok", "server", f"background pid {running_pid()}"))
    elif port_open(port):
        checks.append(Check("info", "server", f"something already answers on :{port}",
                            "seconded stop, or stop the other program"))
    else:
        checks.append(Check("ok", "ports", f":{port} free"
                            + (f", :{(p or {}).get('https_port', DEFAULT_HTTPS_PORT)} free"
                               if (p or {}).get("https_port") else "")))
    try:
        free_gb = shutil.disk_usage(os.path.expanduser("~")).free / 1e9
        checks.append(Check("ok" if free_gb > 10 else "warn", "disk", f"{free_gb:.0f} GB free",
                            "" if free_gb > 10 else "models + recordings want ~10-20 GB headroom"))
    except OSError:
        pass
    # first-run model downloads stall when the sources are unreachable or
    # TLS is intercepted — check them the way the downloader does (requests +
    # CDN redirect), where the OS-trust-store patch is visible, and name the fix
    hf = (os.environ.get("HF_ENDPOINT") or "https://huggingface.co").rstrip("/")
    fix = ("behind a proxy? export HTTPS_PROXY=… ; huggingface.co unreachable "
           "from your network? export HF_ENDPOINT=https://hf-mirror.com "
           "(mirror) and retry")
    cert_fix = ("TLS interception — the network re-signs certificates. Fix: "
                "rerun setup (installs truststore → OS certificate store), "
                "or export SSL_CERT_FILE=<corporate-ca.pem> / "
                "REQUESTS_CA_BUNDLE=<ca.pem> and retry")
    try:                                     # mirror the server's TLS handling
        import llm_setup
        llm_setup.use_os_trust_store()
    except Exception:
        pass
    try:
        import requests
    except ImportError:
        requests = None
    targets = ((f"models: {hf}", hf + "/gpt2/resolve/main/config.json"),
               ("models: api.github.com", "https://api.github.com"))
    for label, url in targets:
        try:
            if requests is not None:
                r = requests.get(url, timeout=8, allow_redirects=True,
                                 headers={"User-Agent": "seconded-cli"})
                r.close()
                status = r.status_code
            else:                            # stdlib fallback (no CDN hop)
                status, _ = http_get(url, timeout=8)
            checks.append(Check("ok", label, f"reachable (HTTP {status})"))
        except Exception as e:
            bad = "certificate" in str(e).lower()
            checks.append(Check("warn", label,
                                f"unreachable — first-run model downloads "
                                f"will stall ({type(e).__name__})",
                                cert_fix if bad else fix))
    return checks


def do_doctor(argv) -> int:
    ap = argparse.ArgumentParser(prog="seconded doctor", parents=[_COMMON],
                                 description="check everything the server needs")
    args = ap.parse_args(argv)
    p = load_profile(args.profile or DEFAULT_PROFILE)
    print(head("seconded doctor") + dim(f"  (profile: {args.profile or DEFAULT_PROFILE})\n"))
    bad = 0
    for chk in doctor_checks(p):
        print(chk.render())
        bad += chk.level == "fail"
    hp = (p or {}).get("https_port")
    if hp:
        print(dim(f"\nLAN address phones should use: https://{lan_ip()}:{hp}/"))
    else:
        print(dim(f"\nLAN address phones should use: http://{lan_ip()}:"
                  f"{(p or {}).get('port', DEFAULT_PORT)}/ (uploads/downloads; "
                  "mic on phones needs HTTPS — see the README)"))
    return 1 if bad else 0


# -------------------------------------------------------------------- main

_COMMON = argparse.ArgumentParser(add_help=False)
_COMMON.add_argument("-p", "--profile", metavar="NAME",
                     help="config profile to use (default: 'default')")
_COMMON.add_argument("-y", "--yes", action="store_true",
                     help="no questions — reuse the saved profile as-is")
_COMMON.add_argument("-V", "--version", action="version",
                     version=f"seconded {__version__}")


def main(argv=None) -> int:
    # status glyphs (✓ ⚠ ✗) must survive a piped/redirected stdout on a
    # cp1252/cp936 Windows console — reconfigure, don't UnicodeEncodeError
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    sub = {"launch": do_launch, "doctor": do_doctor,
           "stop": do_stop, "status": do_status}
    if argv and argv[0] in sub:
        cmd, rest = argv[0], argv[1:]
    elif argv and not argv[0].startswith("-"):
        print(fail(f"unknown command: {argv[0]}"))
        print("commands: launch · doctor · stop · status  (see seconded --help)")
        return 2
    else:                      # `seconded` / `seconded --yes` = launch
        cmd, rest = "launch", argv
    try:
        return sub[cmd](rest)
    except KeyboardInterrupt:
        # Ctrl-C anywhere in the wizard/launcher = leave, change nothing.
        print(dim("\ninterrupted — nothing was changed."))
        return 130


if __name__ == "__main__":
    sys.exit(main())
