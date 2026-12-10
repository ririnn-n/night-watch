# Night Watch

Real-time fraud rule engine for BYTE CITY AI Hackathon, RUET CSE Fest 2K27, Mission 01.
One HTTP service: `GET /health` and `POST /decide`.

<!-- Every TODO must be filled in before 9:45 PM. -->

- Live URL: TODO

## Setup

TODO: install and run commands, with the environment variables from `.env.example`.

## How it works

TODO: event ordering, ledger, features, and how the English rules are compiled.

## Tech stack

TODO: language, framework, hosting.

## Testing

The checker plays 16 test nights against a running service. It needs only Python 3.9+.

    python checker/check.py http://localhost:8000

See [checker/README.md](checker/README.md).

## AI tools used

- Puku (Claude Opus 4.8): service code. TODO: confirm
- Claude Code (Claude Opus 5.5): test checker in `checker/`, repository setup
- Claude (claude.ai): planning, `SPEC.md` and `replay.py`. TODO: confirm
- Model called by the running service to read the rules: TODO

## Credits

Night 0 practice data (`Night_Watch_Night_0.json`) is from the organizers.
TODO: list every open-source library and API used.
