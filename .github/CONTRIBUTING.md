# Contributing to Seconded

Thanks for helping! Here's how things work here.

## Get set up for development

```bash
git clone https://github.com/yyd330/seconded && cd seconded
./setup.sh                 # or ./seconded — creates .venv + installs everything
source .venv/bin/activate
pip install pytest         # dev-only; tests need nothing else
```

You do **not** need the ML models to contribute: the whole unit suite is
designed to run with just `flask requests numpy soundfile pytest` — heavy
backends are faked or guarded (that's also how CI runs it):

```bash
python -m pytest tests/ -q            # everything, ~1 min
python tests/test_tiers.py            # each file also runs standalone
```

For end-to-end work (real ASR/LLM), install the full requirements and either
use `./seconded` or run `python server.py --file samples/sample_meeting_mixed.wav`
— the bundled sample goes through the whole pipeline and writes artifacts to
`~/.local/share/seconded/meetings/`.

## Where things live

| File | Role |
|---|---|
| `cli.py` | the `seconded` command (wizard, profiles, doctor) — **stdlib only**, it must run on broken installs |
| `server.py` | Flask app: routes, SSE, session state, final pipeline |
| `asr_engine.py` / `live.py` | offline ASR backends / streaming live lane |
| `diarize.py` `voices.py` | speaker separation / enrolled voice profiles |
| `summarize.py` `translate.py` `translator.py` | LLM-backed features (any OpenAI-compatible endpoint) |
| `tiers.py` | model bundles + hardware detection |
| `static/` | zero-build vanilla JS front end (no npm, no framework) |

Conventions we keep: Python 3.10+ but CI-safe; license header at the top of
every `.py`; server code paths importable without torch (tests prove it);
user-visible strings go through `static/i18n.js` (en/zh/zh-TW/es).

## Making the change

- Branch off `main`; keep commits self-contained. Commit messages are terse
  imperatives ("Fix …", "Add …"), body explains *why*.
- **Add a regression test for every bug fix** — this project's best fixes
  came with one (see `tests/test_voices.py` for style). New `tests/test_*.py`
  files are picked up automatically by CI.
- Run before pushing: `python -m pytest tests/ -q` and
  `python -m compileall -q . -x '(\.venv|__pycache__)'`; for `static/`,
  `node --check static/app.js static/i18n.js`.
- If behaviour or flags change: update `README.md` (and the flag/env tables).
  Translations may lag — say so in the PR and translate what you can.

## Reporting bugs

Use the [bug report template](https://github.com/yyd330/seconded/issues/new?template=bug_report.yml).
Paste the output of `seconded doctor` (or `python cli.py doctor`) — it answers
most questions before you type them. Include OS, Python version, and which
model/endpoint you use (minus tokens).

## Pull requests

Explain the problem and the approach; link the issue. If it fixes a crash or
a wrong result, include the test that would have caught it. CI must be green.
We will happily help you land small fixes — an imperfect PR beats a perfect
issue.

## Scope guardrails

Seconded is fully local by design: **no cloud calls, no accounts, no build
step**. Features requiring any of those will likely be declined. Anything
touching voice cloning must preserve the enrollment-is-consent invariant
(see `voices.py` and issue #4).
