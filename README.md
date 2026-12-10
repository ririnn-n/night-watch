# Night Watch

Real-time fraud rule engine for BYTE CITY AI Hackathon, RUET CSE Fest 2K27, Mission 01.
One HTTP service: `GET /health` and `POST /decide`.

<!-- Every TODO must be filled in before 9:45 PM. -->

- Live URL: TODO

## Setup

    pip install -r requirements.txt
    uvicorn app:app --host 0.0.0.0 --port 8000 --workers 1

Use exactly one worker and one instance: every night is kept in memory. On a host that sets `PORT`, use `--port $PORT`.
No API key is needed.

## How it works

| File | Job |
|---|---|
| `app.py` | HTTP, duplicates, holding early events until it is their turn |
| `validation.py` | 400 errors, before an event can touch the night |
| `session.py` | One night: order, gap timeout, stored answers |
| `rule_parser.py` | Turns one spoken rule into an exact condition, outcome and stop flag |
| `rule_engine.py` | Compiles rulesets, evaluates conditions, combines matched rules |
| `features.py` | Every built-in fact and feature, computed from the night's history |
| `pipeline.py`, `ledger.py` | The seven decision steps, balances, holds, verdicts, freezes |

The parser is deterministic. It splits a rule on its grouping words ("both", "either", "all of these") and accepts
a reading only if every piece is one complete comparison. It finds a feature by its properties (what is counted, for
whom, over which window, whether the current event counts), so a window the keyword table lacks becomes a missing fact.
It also reports whether it is sure. When it is not, `rule_ai.py` can ask an AI model, if `LLM_API_KEY` and `LLM_MODEL`
are set. Otherwise, or if the model fails or takes over 5 seconds, the parser's best guess is used.

## Tech stack

Python, FastAPI, Uvicorn. Hosting: Render (settings in `render.yaml`)

## Testing

The checker plays 20 test nights against a running service. It needs only Python 3.9+.

    python checker/check.py http://localhost:8000

See [checker/README.md](checker/README.md). More nights, in the Night 0 format:

    python replay.py http://localhost:8000 tests/nights/night_burst_30.json --fresh
    python test_rule_ai.py

## AI tools used

- Puku (Claude Opus 4.8): service code. TODO: confirm
- Claude Code (Claude Opus 5.5): `rule_parser.py`, `rule_engine.py`, event ordering and verdict fixes, test checker in `checker/`, repository setup
- Claude (claude.ai): planning, `SPEC.md` and `replay.py`. TODO: confirm
- The running service needs no AI model. TODO: if `LLM_MODEL` is set on the host, name it here

## Credits

Night 0 practice data (`Night_Watch_Night_0.json`) is from the organizers.
Open-source libraries: FastAPI, Uvicorn.
