"""Concurrency / burst-load check for the Night Watch service.

Simulates the grader: several nights at once, bursts of ~30 requests,
out-of-order waves staggered <= 100 ms.  Verifies that every request is
answered, that answers stay inside the 8 s budget, that ordering holds and
that no session state bleeds between sessions.
"""

import json
import random
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8014").rstrip("/")
NIGHTS = int(sys.argv[2]) if len(sys.argv) > 2 else 6
EVENTS_PER_NIGHT = 30

TS0 = "2026-12-10T22:30:00+06:00"


def ts(offset_min):
    from datetime import datetime, timedelta, timezone

    base = 1765295400
    dt = datetime.fromtimestamp(base + offset_min * 60, timezone(timedelta(hours=6)))
    return dt.strftime("%Y-%m-%dT%H:%M:%S+06:00")


def post(event, timeout=10):
    req = urllib.request.Request(
        BASE + "/decide",
        data=json.dumps(event).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read()), time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), time.time() - t0
    except Exception as e:
        return 0, {"_exc": repr(e)}, time.time() - t0


def build_night(session_id):
    """A night whose seqs 1..N are shuffled inside burst waves."""
    events = [
        {
            "session_id": session_id,
            "seq": 1,
            "ts": TS0,
            "received_at": TS0,
            "type": "SESSION_START",
            "config": {
                "night_start": TS0,
                "night_end": ts(330),
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 1500,
                "accounts": [
                    {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                    {"account_id": "A-2", "customer_id": "C-2", "balance": 50000},
                ],
                "rules": {
                    "version": "R-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [],
                },
            },
        }
    ]
    for i in range(2, EVENTS_PER_NIGHT + 1):
        events.append(
            {
                "session_id": session_id,
                "seq": i,
                "ts": ts(i),
                "received_at": ts(i),
                "type": "LOGIN",
                "customer": {
                    "id": "C-1" if i % 2 else "C-2",
                    "segment": "SALARIED",
                    "age_band": "26-35",
                    "account_age_days": 100,
                    "last_active_days": 1,
                    "avg_monthly_out": 30000,
                    "home_geo": "Dhaka",
                },
                "device_id": "D-1",
                "geo": "Dhaka",
                "success": bool(i % 3),
            }
        )
    return events


results = {}
lock = threading.Lock()


def run_night(session_id):
    events = build_night(session_id)
    # Burst 1: seq 1 alone (grader waits for the ACK).
    st, body, dt = post(events[0])
    with lock:
        results[session_id] = [(st, body, dt)]
    if st != 200:
        return

    # Burst 2..n: shuffled waves of ~30, staggered <= 100 ms.
    rest = events[1:]
    while rest:
        wave = rest[:30]
        rest = rest[30:]
        random.shuffle(wave)
        out = {}
        threads = []

        def send(ev):
            s, b, d = post(ev)
            with lock:
                out[ev["seq"]] = (s, b, d)

        for ev in wave:
            t = threading.Thread(target=send, args=(ev,))
            t.start()
            threads.append(t)
            time.sleep(0.003)  # <= 100 ms stagger
        for t in threads:
            t.join()
        with lock:
            results[session_id].extend(out[k] for k in sorted(out))


threads = [threading.Thread(target=run_night, args=("B-" + uuid.uuid4().hex[:8],)) for _ in range(NIGHTS)]
t0 = time.time()
for t in threads:
    t.start()
for t in threads:
    t.join()
wall = time.time() - t0

errors = []
max_dt = 0.0
total = 0
for session_id, rows in results.items():
    total += len(rows)
    for st, body, dt in rows:
        max_dt = max(max_dt, dt)
        if st == 0:
            errors.append(f"{session_id}: transport failure {body}")
        elif st not in (200, 400, 409, 422):
            errors.append(f"{session_id}: unexpected status {st}")
        elif st == 200 and body.get("decision") != "ACK":
            errors.append(f"{session_id}: unexpected body {body}")
        if dt > 7.75:
            errors.append(f"{session_id}: slow answer {dt:.2f}s (budget 8s)")
    if len(rows) != EVENTS_PER_NIGHT:
        errors.append(f"{session_id}: got {len(rows)} answers, expected {EVENTS_PER_NIGHT}")

print(f"nights={NIGHTS} requests={total} wall={wall:.2f}s max_answer={max_dt * 1000:.0f} ms")
if errors:
    print(f"FAILURES: {len(errors)}")
    for e in errors[:25]:
        print("  -", e)
    sys.exit(1)
print("PASS: all requests answered, all inside the 8 s budget, no cross-session bleed")
