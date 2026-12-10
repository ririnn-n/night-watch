# Night Watch

A real-time fraud decision service for **BYTE CITY AI Hackathon, RUET CSE Fest 2K27, Mission 01: Night Watch**.

A bank streams one night of events (logins, SIM swaps, transfers, card payments and more). For every payment the service
decides **APPROVE**, **HOLD** or **DECLINE**, and says why. The fraud rules arrive as plain English and can change during the night.

- **Live URL:** https://night-watch-ipwt.onrender.com
- **Health check:** https://night-watch-ipwt.onrender.com/health

## Contents

[Features](#features) · [API](#api) · [Setup](#setup) · [How it works](#how-it-works) · [Project files](#project-files) · [Testing](#testing) ·
[Deployment](#deployment) · [Design decisions](#design-decisions) · [Known limits](#known-limits) · [AI tools used](#ai-tools-used) · [Credits](#credits)

## Features

- Reads spoken English fraud rules with our own parser. **No API key and no AI model is needed.**
- Processes events strictly by `seq`, even when they arrive out of order.
- Gives up on a missing event after the gap timeout (1.5 seconds), so one lost event never blocks the night.
- Answers a repeated event with exactly the first answer, so money never moves twice.
- Tracks balances, holds, analyst verdicts, frozen accounts and the hourly hold capacity.
- Computes every feature and built-in fact in the bank's keyword table.
- Runs many nights at the same time, each fully separate.
- Validates every event before it can change anything.

## API

| Endpoint | Purpose |
|---|---|
| `GET /health` | Returns `{"status": "ok"}` |
| `POST /decide` | Takes one event and returns the decision |

Example answer from the official practice night. The SIM was swapped 15 minutes earlier, after two failed logins:

```json
{
  "decision": "HOLD",
  "reason_codes": ["ACCOUNT_TAKEOVER"],
  "matched_rules": ["R-ATO-03"],
  "actions": [],
  "balance_after": 65000,
  "facts": {
    "f.mins_since_sim_swap": 15,
    "counterparty.is_new": true,
    "f.out_count_10m": 0,
    "f.failed_logins_45m": 2
  }
}
```

Payment answers also carry a short `explanation`. Events that are not payments are answered with `ACK`.

| Status | When |
|---|---|
| 400 | The event is invalid. Nothing changes, and a corrected event with the same `seq` is still accepted |
| 409 `PAYLOAD_MISMATCH` | This `seq` was already used with different content |
| 409 `STALE_SEQ` | The night has already moved past this `seq` |
| 422 | The ruleset itself is malformed |

## Setup

Needs a recent Python 3. Tested on Python 3.14.

    git clone https://github.com/ririnn-n/night-watch.git
    cd night-watch
    pip install -r requirements.txt
    uvicorn app:app --host 0.0.0.0 --port 8000 --workers 1

Then open http://localhost:8000/health.

Use exactly **one worker and one instance**: every night is kept in memory.

### Optional settings

The service works with none of these. They switch on an AI backup for rules the parser is unsure about.

| Variable | Meaning |
|---|---|
| `LLM_API_KEY` | Key for any OpenAI-compatible service |
| `LLM_MODEL` | Model name |
| `LLM_BASE_URL` | Service address, default `https://api.openai.com/v1` |

## How it works

### 1. Receiving an event

1. Read and validate the event.
2. If this `seq` was already answered, return the stored answer.
3. Wait until every earlier event is done. Only an event that never arrived counts as missing.
4. Process the event and store the answer.

### 2. Deciding a payment

1. Money coming in is credited and approved.
2. A frozen account is declined.
3. Too little available balance is declined.
4. The live rules are evaluated.
5. If that Dhaka hour's hold capacity is already used up, a HOLD becomes an APPROVE with `HOLD_CAPACITY_EXCEEDED`.
6. A matching DECLINE rule may freeze the account.
7. The money moves. A HOLD reserves it until an analyst says FRAUD (it goes back) or LEGIT (it is paid out).

A FRAUD verdict on a transfer also marks its payee as a confirmed fraudster.

### 3. Reading the rules

`rule_parser.py` turns each sentence into an exact condition, an outcome and a stop flag:

- It splits the sentence on its grouping words ("both", "either", "all of these") and accepts a reading only if every piece is one complete comparison.
- It finds a feature by its properties: what is counted, for whom, over which window, and whether the current event counts.
- A feature the keyword table does not define becomes a missing fact. It is never replaced with a similar one.
- It reports whether it is sure. If it is not, the optional AI backup is asked. With no key, or if the AI fails or takes over 5 seconds, the parser's best guess is used.

## Project files

| File | Job |
|---|---|
| `app.py` | HTTP, duplicates, holding early events until it is their turn |
| `validation.py` | 400 errors, before an event can touch the night |
| `session.py` | One night: order, gap timeout, stored answers |
| `rule_parser.py` | Turns one spoken rule into an exact condition |
| `rule_engine.py` | Compiles rulesets, evaluates conditions, combines matched rules |
| `rule_ai.py` | Optional AI backup, off by default |
| `features.py` | Every built-in fact and feature, computed from the night's history |
| `pipeline.py` | The decision steps |
| `ledger.py` | Balances, holds, verdicts and freezes |
| `render.yaml` | Deployment settings |
| `replay.py` | Replays a recorded night against a running service |
| `checker/` | Our independent test checker |
| `tests/nights/` | Extra test nights |
| `SPEC.md` | Our working notes on the rules of the problem |
| `TEAM.md` | How the team works with the repository |

## Testing

Start the service, then:

| Command | What it checks |
|---|---|
| `python replay.py http://localhost:8000 Night_Watch_Night_0.json --fresh --dups` | The official Night 0, then every event again |
| `python replay.py http://localhost:8000 tests/nights/night_burst_30.json --fresh` | One of 5 extra nights |
| `python checker/check.py http://localhost:8000` | 20 nights played at the same time |
| `python checker/test_parser.py` | Rule reading against hand translations |
| `python checker/fuzz_parser.py 1500 1` | Rule reading on random nested rules |
| `python checker/compare_features.py` | Every feature against the reference engine |
| `python test_sections.py http://localhost:8000` | Events and ordering |
| `python test_sections_4_7.py http://localhost:8000` | Money, holds and verdicts |
| `python test_rule_ai.py` | The optional AI backup, with a fake model |

### Results on 10 December 2026

| Test | Where | Result |
|---|---|---|
| Official Night 0, with duplicates | Live service | 7 / 7, 0 failures |
| 5 extra nights | Live service | All match |
| 20-night checker | Live service | 0 failures, slowest reply 4.7 s (limit 8 s) |
| Feature comparison | Local | 29,640 values, 0 wrong |
| Hand-written rule wordings | Local | 194 of 196 read correctly and with confidence, the other 2 flagged as unsure |
| Random nested rules | Local | 9,000 rules, about 1.6% misread, all of those flagged as unsure |
| `test_sections.py`, `test_sections_4_7.py` | Local | 44 / 44 and 117 / 117 |

The checker's reference engine, `checker/oracle.py`, was written separately from the service, from the problem PDFs.
More in [checker/README.md](checker/README.md).

## Deployment

Hosted on **Render** with the settings in [`render.yaml`](render.yaml):

1. In the Render dashboard choose **New > Blueprint** and connect this repository.
2. Choose **Deploy Blueprint**. No environment variables are needed.
3. Open `/health` on the new address.

Automatic deploys are off in `render.yaml`, so a push does not change the running service.
Free services sleep when idle, so a scheduled job requests `/health` every 5 minutes.

## Design decisions

- **Several matching rules.** As the organizers clarified, the strictest decision wins (DECLINE, then HOLD, then APPROVE), and `reason_codes` lists only the reasons of the matched rules with that decision. `matched_rules` still lists every matched rule. Only `rule_engine.combine()` decides this.
- **A parser instead of an AI model.** It is fast, gives the same answer every time, and cannot fail because of a key, a limit or an outage.
- **State in memory.** A night is short and its events must be processed in order, so one process is simple and fast.
- **Invalid events keep their slot open.** They change nothing, so a valid event with the same `seq` can still arrive.

## Known limits

- A restart of the service loses the nights in progress, because state is kept in memory.
- Very unusual rule wording can be misread. A rule that cannot be read at all never matches.
- The AI backup was tested only with a fake model, and it is off by default.

## Tech stack

Python, FastAPI, Uvicorn. Hosting: Render.

## AI tools used

- **Puku** (Claude Opus 4.8): service code.
- **Claude Code** (Claude Opus 5.5): `rule_parser.py`, `rule_engine.py`, `rule_ai.py` (adapted from a translator by a team member), fixes to event ordering and verdicts, the checker in `checker/`, deployment settings, documentation and repository setup.
- **Claude** (claude.ai): planning, `SPEC.md` and `replay.py`.

The running service uses no AI model.

## Credits

- Night 0 practice data (`Night_Watch_Night_0.json`) is from the organizers.
- Open-source libraries: FastAPI, Uvicorn.
