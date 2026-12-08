#!/usr/bin/env python3
"""Unit tests for cli.py — the `seconded` launcher/doctor.

Stdlib-only and hermetic: SECONDED_HOME points at a temp dir so profiles
and pidfiles never touch the real config. Run with: python tests/test_cli.py
"""
import json
import os
import socket
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="seconded-cli-test-")
os.environ["SECONDED_HOME"] = _TMP

import cli


def test_profile_roundtrip_and_perms():
    print("Testing profile save/load + 0600 perms...")
    p = {"name": "home", "tier": "auto", "port": 8765, "https_port": 8766,
         "llm": {"url": "http://x/v1/chat/completions", "model": "m"}, "token": "s3cret"}
    path = cli.save_profile(p)
    assert cli.load_profile("home") == p
    assert cli.load_profile("nope") is None
    if os.name != "nt":
        assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    names = cli.list_profiles()
    assert "home" in names
    print("  OK")


def test_server_args_compile():
    print("Testing profile → server flag compilation...")
    a = cli.server_args({"tier": "balanced", "port": 9000, "https_port": 9001,
                         "llm": {"url": "http://h:1234/v1/chat/completions", "model": "mm"},
                         "token": "tk"})
    assert a[:2] == ["--port", "9000"]
    for pair in (["--https-port", "9001"], ["--tier", "balanced"],
                 ["--summary-url", "http://h:1234/v1/chat/completions"],
                 ["--summary-model", "mm"], ["--llm-url", "http://h:1234/v1/chat/completions"],
                 ["--llm-model", "mm"], ["--auth-token", "tk"]):
        assert pair == a[a.index(pair[0]):a.index(pair[0]) + 2], pair
    # no LLM / no token / no https → clean minimal args
    b = cli.server_args({"tier": "auto", "port": 8765})
    assert b == ["--port", "8765", "--tier", "auto"], b
    # declining the auto-installed LLM compiles to --llm-install off;
    # accepting it (llm_auto true) compiles to nothing (auto is default)
    c = cli.server_args({"tier": "auto", "port": 8765, "llm_auto": False})
    assert c[-2:] == ["--llm-install", "off"], c
    d = cli.server_args({"tier": "auto", "port": 8765, "llm_auto": True})
    assert d == ["--port", "8765", "--tier", "auto"], d
    # an explicit LLM endpoint always wins over the opt-out
    e = cli.server_args({"tier": "auto", "port": 8765, "llm_auto": False,
                         "llm": {"url": "http://h:1/v1/chat/completions",
                                 "model": "m"}})
    assert "--llm-install" not in e, e
    print("  OK")


def test_tier_llm_note_respects_choice():
    print("Testing wizard LLM size hint follows the chosen tier...")
    # each explicit tier names itself and its own size — never the
    # hardware-recommended one (Windows bug report: chose minimum, was
    # shown the balanced size)
    sizes = {}
    for t in ("minimum", "balanced", "best"):
        note = cli.tier_llm_note(t)
        assert f"tier {t}" in note, (t, note)
        sizes[t] = note
    assert sizes["minimum"] != sizes["balanced"] != sizes["best"]
    # auto / off fall back to the hardware suggestion, still naming a tier
    assert "tier " in cli.tier_llm_note("auto")
    assert "tier " in cli.tier_llm_note("off")
    print("  OK")


def test_chat_url_normalization():
    print("Testing chat URL normalization...")
    assert cli.chat_url("http://h:1/v1") == "http://h:1/v1/chat/completions"
    assert cli.chat_url("http://h:1") == "http://h:1/v1/chat/completions"
    assert cli.chat_url("http://h:1/v1/chat/completions") == "http://h:1/v1/chat/completions"
    print("  OK")


def test_probe_llm_absent_server():
    print("Testing probe_llm against a dead port...")
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert cli.probe_llm(f"http://127.0.0.1:{port}/v1", timeout=0.3) is None
    print("  OK")


def test_probe_llm_parses_models():
    print("Testing probe_llm parses an OpenAI-style /models body...")
    orig = cli.http_get
    body = json.dumps({"data": [{"id": "alpha"}, {"id": "beta"}]}).encode()
    cli.http_get = lambda url, timeout=2.0: (200, body)
    try:
        assert cli.probe_llm("http://x/v1/chat/completions") == ["alpha", "beta"]
    finally:
        cli.http_get = orig
    print("  OK")


def test_port_helpers():
    print("Testing port_free / port_open / ask_port conflict slide...")
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(128)                # a real server accepts; a backlog of 1 fills
    port = s.getsockname()[1]
    assert cli.port_open(port)
    assert not cli.port_free(port)       # live listener must count as busy
    # scripted (non-tty) run against a port in the avoid-set must skip it
    # (that's how the profile keeps http and https apart), and not hang
    chosen = cli.ask_port("HTTPS port", port, avoid={port})
    assert chosen != port and cli.port_free(chosen)
    s.close()
    print("  OK")


def test_main_routing():
    print("Testing command routing...")
    assert cli.main(["bogus-command"]) == 2
    print("  OK")


def test_status_reports_down():
    print("Testing `status` on a free port reports not-running (exit 1)...")
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    cli.save_profile({"name": "down", "port": port, "https_port": None})
    assert cli.main(["status", "-p", "down"]) == 1
    print("  OK")


def test_doctor_runs_without_profile():
    print("Testing doctor with no profile...")
    rc = cli.main(["doctor", "-p", "nonexistent"])
    assert rc in (0, 1)          # 1 only if a hard check fails
    print("  OK")


def test_yes_defaults_no_profile():
    """--yes without a saved profile must compile a sane default profile —
    HTTP-only: HTTPS is opt-in, so a stock Windows box never needs a cert."""
    print("Testing --yes default profile (HTTP-only)...")
    p = {"name": "d", "tier": "auto", "port": cli.DEFAULT_PORT,
         "https_port": None, "llm": None, "token": None}
    a = cli.server_args(p)
    assert a == ["--port", str(cli.DEFAULT_PORT), "--tier", "auto"], a
    assert "--https-port" not in a
    print("  OK")


def test_profile_name_traversal_rejected():
    """`-p ../evil` must never escape the profiles dir (voices.py lesson)."""
    print("Testing profile name path-traversal rejection...")
    for bad in ("../evil", "a/b", "..", "x\\y", ""):
        try:
            cli.profile_path(bad)
            raise AssertionError(f"accepted {bad!r}")
        except SystemExit:
            pass
    assert cli.profile_path("ok.name-1_2").endswith("ok.name-1_2.json")
    print("  OK")


def test_ask_port_slide_above_default():
    """Scripted slide starts at the *requested* port even when > default
    (a range bounded by the default could come up empty and loop)."""
    print("Testing ask_port slide beyond the default bound...")
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(128)                # see test_port_helpers re: accept backlog
    busy = s.getsockname()[1]
    chosen = cli.ask_port("HTTP port", busy)       # non-tty: must slide once
    assert chosen != busy and chosen > busy and cli.port_free(chosen)
    s.close()
    print("  OK")


def test_ctrl_c_cancels_instead_of_defaulting():
    """Ctrl-C at a prompt means CANCEL (exit 130), not 'accept the default
    and keep going' — that was 'even Ctrl-C cannot force quit the setup'."""
    print("Testing Ctrl-C during prompts...")
    import builtins

    class _TTY:
        def isatty(self):
            return True

    orig, orig_stdin = builtins.input, cli.sys.stdin
    cli.sys.stdin = _TTY()           # force the interactive branch
    builtins.input = lambda *a: (_ for _ in ()).throw(KeyboardInterrupt())
    try:
        try:
            cli.ask("Port?", default="8765")
            raise AssertionError("ask() swallowed KeyboardInterrupt")
        except KeyboardInterrupt:
            pass                       # correct: it propagates
    finally:
        builtins.input = orig
        cli.sys.stdin = orig_stdin

    orig_launch = cli.do_launch
    def interrupted(argv):
        raise KeyboardInterrupt
    cli.do_launch = interrupted
    try:
        assert cli.main(["launch"]) == 130
    finally:
        cli.do_launch = orig_launch
    print("  OK")


if __name__ == "__main__":
    tests = [
        test_profile_roundtrip_and_perms,
        test_server_args_compile,
        test_tier_llm_note_respects_choice,
        test_chat_url_normalization,
        test_probe_llm_absent_server,
        test_probe_llm_parses_models,
        test_port_helpers,
        test_main_routing,
        test_status_reports_down,
        test_doctor_runs_without_profile,
        test_yes_defaults_no_profile,
        test_profile_name_traversal_rejected,
        test_ask_port_slide_above_default,
        test_ctrl_c_cancels_instead_of_defaulting,
    ]
    failed = 0
    for t in tests:
        try:
            t()
        except Exception as e:
            print(f"  FAIL {t.__name__}: {e}")
            failed += 1
    sys.exit(1 if failed else 0)
