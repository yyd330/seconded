# Troubleshooting

Start with the one command that knows all of this:

```bash
seconded doctor        # or: ./seconded doctor / python cli.py doctor
```

## Setup & startup

**“no Python >= 3.10 found”**
Seconded needs Python 3.10–3.13 (3.12 recommended).
macOS: `brew install python@3.12` · Windows: `winget install Python.Python.3.12` ·
Debian/Ubuntu: `sudo apt install python3-venv python3-pip`.

**“Existing .venv/ is broken”**
The venv was created with an interpreter that no longer exists (upgraded
Python, moved folder). Fix: `rm -rf .venv && ./setup.sh`.

**pip install fails / crashes mid-install**
Rerun `./seconded` — it resumes the install. `torch` and the ML stack are
several GB; slow connections can time out: rerun and it continues from cache.

**First run sits on “downloading model” / “loading ASR” for very long (or forever)**
First-run downloads come from Hugging Face (models) and GitHub (llama.cpp).
They resume from cache — but if they stall on a machine that *does* have
internet, the network path to those hosts is the problem, not Seconded:
- Run `seconded doctor` — it reports whether `huggingface.co` and
  `api.github.com` are reachable, using the same TLS stack as the downloads.
- **“SSL: CERTIFICATE_VERIFY_FAILED … self-signed certificate in certificate
  chain”** (and endless `Retrying in 5s` lines for `us.aws.cdn.hf.co`): your
  network is a corporate/school network that re-signs HTTPS with its own root
  CA. Browsers and Seconded's own server trust it via the Windows/macOS
  certificate store; Seconded now installs that same trust for every download
  automatically (the `truststore` package). On an install predating it, rerun
  `./seconded` (or `pip install -r requirements.txt`). If your IT team hands
  you a CA bundle instead, `export SSL_CERT_FILE=/path/ca.pem`
  (PowerShell: `$env:SSL_CERT_FILE="C:\path\ca.pem"`) — that choice always
  wins.
- Behind a corporate proxy: `export HTTPS_PROXY=http://…` (PowerShell:
  `$env:HTTPS_PROXY="http://…"`) and start again — downloads follow it.
- Where huggingface.co is unreachable/blocked: point every download at a
  mirror with `export HF_ENDPOINT=https://hf-mirror.com` and start again.
- Seconded already avoids Hugging Face's Xet transfer backend by default
  (`HF_HUB_DISABLE_XET=1`) because its extra CDN hosts are commonly
  black-holed by firewalls; only set it to `0` if your network is known to
  like it.

**“Port 8765 is already in use”**
Something else owns the port (or a previous Seconded is running: check
`seconded status`, then `seconded stop`). To move: `seconded launch --reconfigure`,
or run `python server.py --port 9000`.

**Server starts but the web page won't load**
Check you're using the printed port (`http://localhost:8765`). On the same
machine `curl -v http://localhost:8765/api/state` should return JSON.

## Microphone & phones

**Mic button does nothing / “mic blocked”**
Browsers only expose the microphone in a *secure context*: **HTTPS** or
`localhost`. On the server machine `http://localhost:8765` just works. From
other devices either use the HTTPS URL (`seconded launch --reconfigure` →
enable HTTPS), or skip certificates entirely: on that device's browser open
`chrome://flags/#unsafely-treat-insecure-origin-as-secure`, add
`http://<server-ip>:8765`, relaunch the browser — the mic unlocks over plain
HTTP (trusted LAN only).

**“Your connection is not private” on the phone**
Expected for the self-signed certificate (the server makes one itself — no
mkcert/openssl needed): tap *Show advanced → visit* once, or open
`https://<server>:8766/rootca` on the device and install the certificate it
serves (profile download → trust it) to make the warning go away forever. For
a *shared* local CA instead, install [mkcert](https://github.com/FiloSottile/mkcert)
on the **server** machine (`brew install mkcert && mkcert -install`,
`winget install mkcert` on Windows) and restart — `/rootca` then serves the
mkcert root.

**Phone can't reach the server at all**
Same Wi-Fi? Firewall allowing the port? On the server, the launcher prints the
LAN URL (`seconded status` shows it again). Corporate Wi-Fi with client
isolation blocks device-to-device traffic — try a hotspot.

**No “system audio / meeting sound” option (macOS Safari, all Firefox)**
Browser-capture of what you *hear* only works in recent Chrome/Edge
(screen-share + “share tab audio”). Elsewhere: BlackHole (macOS) or a
mixer/recording device, or record on the meeting client and upload the file.

## Transcription & diarization

**First run is slow / seems stuck**
It's downloading models (a few hundred MB to a few GB, HF cache). Watch the
server log — `seconded status` prints its path.

**Summary fails with “exceeds the available context size”**
Fixed automatically since `7def914` (chunk-halving retry). Older versions:
point `--summary-url` at a bigger-context server or set `SUMMARIZE_MAX_CHARS=20000`.

**Summary never arrives / “Cannot connect to summary backend”**
Your LLM endpoint is down or wrong. `seconded doctor` probes it and lists the
models it sees; `seconded launch --reconfigure` fixes the profile. With
nothing configured and `--llm-install auto` (the default), the server brings
its own LLM up — check `GET /api/state` → `models.llm_setup` (and the
`llm setup:` log lines) for the download/launch progress.

**Live translation says it can't reach the backend (or stops on its own)**
Translation and summaries share your LLM endpoint — if it isn't running, the
toggle refuses with a `cannot reach …` message instead of failing silently
mid-meeting, and translation auto-pauses after a run of failures. With the
default `--llm-install auto` a local llama.cpp + tier model is being set up
in the background the first time (the message says so — the model download is
~1.3–5.7 GB, one time; then it comes back with the meeting). Start LM Studio /
Ollama / `llama-server` yourself to use your own instead. `seconded doctor`
shows the models it can see right now.

**Live translation is slow, one block fills with repeated words, or the dubbed voice stutters**
Small/quantized models sometimes fall into a repetition loop, or into hidden
“thinking” output (slow, and loop-prone). Seconded now guards both ways: each
turn gets a token budget scaled to its length, the stream is cut at the
second occurrence of the same sentence (dubbing hears it once), and a backend
that rejects one thinking-off parameter keeps the other instead of silently
re-enabling thinking. If it still happens often, try a larger/less-quantized
model.

**Summary is the model's internal thinking / truncated**
Reasoning models need the thinking switch: for llama.cpp use
`--chat-template-kwargs '{"enable_thinking": false}'` on the server, or a
non-thinking mode in LM Studio. (LM Studio's "use structured output / thinking
budget" settings vary per model.)

**Everything is “Speaker 1”**
Diarization needs separation — continuous overlap confuses any system. Check
the log line `diarization done: N chunks -> K speakers`; tiny meetings (<10 s
per speaker) are below the reliability floor. `--diar-backend ecapa` (default)
is best for Chinese/multilingual.

**Upload of .mkv/.mov fails or has no audio**
`ffmpeg` must be on the server's PATH (`ffmpeg -version`). Windows:
`winget install ffmpeg`; then restart the server from a *new* terminal so the
PATH is picked up.

## Live real-time mode

**No live subtitles during the meeting**
Live subtitles are on by default (`--live-backend auto` picks the best lane:
`hybrid` → `whisper-live` → `sherpa`). If the startup log says
`Live ASR lane: off`, the server's environment has neither `sherpa-onnx` nor
`faster-whisper` — install both for the full experience
(`pip install sherpa-onnx faster-whisper`). With `--live-backend off` (or no
package at all) the classic fallback still shows subtitles per ~45 s block.

**Live text garbled in a non-zh/en meeting**
Only the scrolling *partials* come from the zh+en streaming model; in the
default hybrid lane they are hidden once the commit lane detects another
language, and the committed line (real Whisper, any language) arrives about a
second after each sentence. If you pinned `--live-backend sherpa`, switch back
to `auto` — the streaming model alone only handles zh+en.

**Dubbed voice silent**
🔊 playback is per-device and off by default (autoplay policies). Click 🔊,
check OS output volume, and see the log for `server TTS on`. Missing
`sherpa-onnx` again means browser-voice fallback only.

## Exports & misc

**PDF download gives an error page**
WeasyPrint needs system libraries (pango/cairo): `brew install pango` /
`apt install libpango-1.0-0 libpangocairo-1.0-0`. On Windows PDF export is
currently unsupported — the .md/.vtt/.txt/.wav downloads all work.

**“This decision was seconded by…” — wrong names/owners?**
Summaries are model output: names come from what was *said*. Address people
by name in the meeting, or fix the Markdown after download — it's yours.

**Server slowly eats memory over many days**
Known (documented): long-lived processes grow with total audio transcribed.
Restart (`seconded stop && seconded launch -d`) — on-disk meetings are
unaffected. Systemd users: `systemctl --user restart seconded`.

## Still stuck?

[Open an issue](https://github.com/yyd330/seconded/issues/new?template=bug_report.yml)
with the `seconded doctor` output and the server log tail. Privacy note: both
are local diagnostics — Seconded never sends anything anywhere.
