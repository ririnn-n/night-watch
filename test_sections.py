"""Local checks for the Night Watch sections 2 and 3 behaviour.

Run against a live server:
    python test_sections.py http://127.0.0.1:8012

Exercises:
  * validation error codes (section 2)
  * per-session isolation
  * seq ordering with held requests (section 3)
  * gap timeout -> slot given up, late copy -> STALE_SEQ
  * duplicate replay of the exact stored response
  * PAYLOAD_MISMATCH
  * invalid events changing no state and not taking their seq's turn
"""

import json
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8012"

FAILURES = []
CHECKS = 0


def post(event, base=None, timeout=10, raw=None):
    base = (base or BASE).rstrip("/")
    data = raw if raw is not None else json.dumps(event).encode()
    req = urllib.request.Request(
        base + "/decide", data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read()
    except Exception as e:
        return 0, {"_exc": repr(e)}, time.time() - t0
    try:
        parsed = json.loads(body)
    except Exception:
        parsed = {"_raw": body[:200].decode(errors="replace")}
    return status, parsed, time.time() - t0


def check(name, cond, detail=""):
    global CHECKS
    CHECKS += 1
    if not cond:
        FAILURES.append(f"{name}: {detail}")
        print(f"FAIL  {name}  {detail}")
    else:
        print(f"ok    {name}")


TS0 = "2026-12-10T22:30:00+06:00"


def ts(offset_min):
    base = 1765295400  # 2026-12-10T22:30:00+06:00
    from datetime import datetime, timedelta, timezone

    dt = datetime.fromtimestamp(base + offset_min * 60, timezone(timedelta(hours=6)))
    return dt.strftime("%Y-%m-%dT%H:%M:%S+06:00")


def sid():
    return "T-" + uuid.uuid4().hex[:8]


def start_event(session_id, gap_timeout_ms=1500, hold_capacity=5):
    return {
        "session_id": session_id,
        "seq": 1,
        "ts": TS0,
        "received_at": TS0,
        "type": "SESSION_START",
        "config": {
            "night_start": TS0,
            "night_end": ts(330),
            "hold_capacity_per_hour": hold_capacity,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def login(session_id, seq, minute=10, success=True):
    return {
        "session_id": session_id,
        "seq": seq,
        "ts": ts(minute),
        "received_at": ts(minute),
        "type": "LOGIN",
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 100,
            "last_active_days": 1,
            "avg_monthly_out": 30000,
            "home_geo": "Dhaka",
        },
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": success,
    }


# ---------------------------------------------------------------------------
print("\n== section 2: validation error codes ==")

s = sid()
st, body, _ = post(start_event(s))
check("SESSION_START ok", st == 200 and body.get("decision") == "ACK", f"{st} {body}")

# MALFORMED_JSON
st, body, _ = post(None, raw=b"not json")
check("MALFORMED_JSON", st == 400 and body.get("error") == "MALFORMED_JSON", f"{st} {body}")
st, body, _ = post(None, raw=b"[1,2,3]")
check("MALFORMED_JSON (array)", st == 400 and body.get("error") == "MALFORMED_JSON", f"{st} {body}")

# UNKNOWN_SESSION
ev = login("never-seen-session", 2)
st, body, _ = post(ev)
check("UNKNOWN_SESSION", st == 400 and body.get("error") == "UNKNOWN_SESSION", f"{st} {body}")

# UNKNOWN_TYPE
ev = login(s, 2)
ev["type"] = "NOT_A_TYPE"
st, body, _ = post(ev)
check("UNKNOWN_TYPE", st == 400 and body.get("error") == "UNKNOWN_TYPE", f"{st} {body}")

# MISSING_FIELD (absent) and (null)
ev = login(s, 2)
del ev["device_id"]
st, body, _ = post(ev)
check("MISSING_FIELD (absent)", st == 400 and body.get("error") == "MISSING_FIELD", f"{st} {body}")

ev = login(s, 2)
ev["geo"] = None
st, body, _ = post(ev)
check("MISSING_FIELD (null)", st == 400 and body.get("error") == "MISSING_FIELD", f"{st} {body}")

# INVALID_FIELD: bad types
for label, mutate in [
    ("seq not positive int", lambda e: e.update(seq=0)),
    ("seq bool", lambda e: e.update(seq=True)),
    ("success not bool", lambda e: e.update(success="yes")),
    ("ts malformed", lambda e: e.update(ts="2026-12-10 22:30:00")),
    ("ts wrong offset", lambda e: e.update(ts="2026-12-10T22:30:00+05:00")),
    ("unknown segment", lambda e: e["customer"].update(segment="ROCKET")),
    ("unknown age_band", lambda e: e["customer"].update(age_band="18-30")),
]:
    ev = login(s, 2)
    mutate(ev)
    st, body, _ = post(ev)
    check(f"INVALID_FIELD ({label})", st == 400 and body.get("error") == "INVALID_FIELD", f"{st} {body}")

# INVALID_FIELD: amount rules on a money event
def transfer(session_id, seq, minute=20, amount=5000, account_id="A-1", rail="NPSB", memo=None):
    ev = {
        "session_id": session_id,
        "seq": seq,
        "ts": ts(minute),
        "received_at": ts(minute),
        "type": "TRANSFER",
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 100,
            "last_active_days": 1,
            "avg_monthly_out": 30000,
            "home_geo": "Dhaka",
        },
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-9", "bank": "B", "name": "N", "first_seen": None},
    }
    if memo is not None:
        ev["memo"] = memo
    return ev


for label, amt in [("amount zero", 0), ("amount negative", -5), ("amount float", 5.5), ("amount bool", True)]:
    ev = transfer(s, 2, amount=amt)
    st, body, _ = post(ev)
    check(f"INVALID_FIELD ({label})", st == 400 and body.get("error") == "INVALID_FIELD", f"{st} {body}")

ev = transfer(s, 2)
ev["rail"] = "WIRE"
st, body, _ = post(ev)
check("INVALID_FIELD (unknown rail)", st == 400 and body.get("error") == "INVALID_FIELD", f"{st} {body}")

# MISSING_FIELD: counterparty.first_seen key absent
ev = transfer(s, 2)
del ev["counterparty"]["first_seen"]
st, body, _ = post(ev)
check(
    "MISSING_FIELD (counterparty.first_seen key absent)",
    st == 400 and body.get("error") == "MISSING_FIELD",
    f"{st} {body}",
)

# counterparty.first_seen null is allowed (key present) -> fresh session, seq 2
s2 = sid()
post(start_event(s2))
ev = transfer(s2, 2)
ev["counterparty"]["first_seen"] = None
st, body, _ = post(ev)
check(
    "first_seen null accepted (money event answered)",
    st == 200 and body.get("decision") == "APPROVE",
    f"{st} {body}",
)

# UNKNOWN_ACCOUNT
ev = transfer(s, 3, account_id="A-NOPE")
st, body, _ = post(ev)
check("UNKNOWN_ACCOUNT", st == 400 and body.get("error") == "UNKNOWN_ACCOUNT", f"{st} {body}")

ev = transfer(s, 3, rail="INTERNAL")
ev["counterparty"]["account_id"] = "A-NOPE"
st, body, _ = post(ev)
check(
    "UNKNOWN_ACCOUNT (INTERNAL counterparty)",
    st == 400 and body.get("error") == "UNKNOWN_ACCOUNT",
    f"{st} {body}",
)

# ---------------------------------------------------------------------------
print("\n== section 3: a cascade of missing seqs stays inside one gap window ==")

s = sid()
post(start_event(s, gap_timeout_ms=1500))
t0 = time.time()
st, body, dt = post(login(s, 30, minute=40), timeout=10)
check(
    "cascade: seq 30 answered 200 after one gap window",
    st == 200 and body.get("decision") == "ACK",
    f"{st} {body}",
)
check("cascade: answered within ~1.5-3s", 1.3 <= dt <= 4.0, f"{dt:.3f}s")
# The missing seqs are gone for good.
st, body, _ = post(login(s, 2, minute=10))
check(
    "cascade: missing seq now STALE_SEQ",
    st == 409 and body.get("error") == "STALE_SEQ",
    f"{st} {body}",
)

# ---------------------------------------------------------------------------
print("\n== section 2: invalid events take no state and no seq turn ==")

s = sid()
post(start_event(s))
# seq 2 is invalid; seq 3 must still be processable in order.
ev = login(s, 2)
ev["type"] = "LOGIN"
ev["success"] = "not-a-bool"
st, body, _ = post(ev)
check("invalid seq 2 rejected", st == 400, f"{st} {body}")
st, body, _ = post(login(s, 3, minute=11))
check("seq 3 accepted after invalid seq 2", st == 200 and body.get("decision") == "ACK", f"{st} {body}")

# ---------------------------------------------------------------------------
print("\n== section 3: ordering with held requests ==")

s = sid()
post(start_event(s))
post(login(s, 2, minute=10))
# seq 4 arrives before seq 3 -> seq 4 must be held, seq 3 must go first.
out = {}
def send(seq, ev):
    out[seq] = post(ev)

t4 = threading.Thread(target=send, args=(4, login(s, 4, minute=12)))
t4.start()
time.sleep(0.2)
t3 = threading.Thread(target=send, args=(3, login(s, 3, minute=11)))
t3.start()
t4.join()
t3.join()
check("out-of-order seq 4 answered 200", out[4][0] == 200, f"{out[4][0]} {out[4][1]}")
check("out-of-order seq 3 answered 200", out[3][0] == 200, f"{out[3][0]} {out[3][1]}")
check("seq 4 was held (answered after seq 3 arrived)", out[4][2] >= 0.2, f"{out[4][2]:.3f}s")

# ---------------------------------------------------------------------------
print("\n== section 3: duplicates and PAYLOAD_MISMATCH ==")

s = sid()
post(start_event(s))
st, first, _ = post(login(s, 2, minute=10))
st2, again, _ = post(login(s, 2, minute=10))
check("duplicate replays exact response", st == st2 and first == again, f"{first} vs {again}")

# same seq, different payload
ev = login(s, 2, minute=10)
ev["geo"] = "Chattogram"
st3, mismatch, _ = post(ev)
check(
    "PAYLOAD_MISMATCH 409",
    st3 == 409 and mismatch.get("error") == "PAYLOAD_MISMATCH",
    f"{st3} {mismatch}",
)

# received_at is ignored in the payload comparison
ev = login(s, 2, minute=10)
ev["received_at"] = "2099-01-01T00:00:00+06:00"
st4, same, _ = post(ev)
check("received_at ignored for dup compare", st4 == 200 and same == first, f"{st4} {same}")

# ---------------------------------------------------------------------------
print("\n== section 3: gap timeout and STALE_SEQ ==")

s = sid()
post(start_event(s, gap_timeout_ms=600))
post(login(s, 2, minute=10))
# seq 4 arrives, seq 3 never arrives -> after the gap timeout the slot is
# given up and seq 4 continues.
t0 = time.time()
st, body, dt = post(login(s, 4, minute=12), timeout=10)
check("gap timeout: seq 4 answered 200", st == 200 and body.get("decision") == "ACK", f"{st} {body}")
check("gap timeout: answered after ~0.6s", 0.55 <= dt <= 3.0, f"{dt:.3f}s")
# The late copy of seq 3 is stale.
time.sleep(0.1)
st, body, _ = post(login(s, 3, minute=11))
check(
    "late seq 3 -> STALE_SEQ 409",
    st == 409 and body.get("error") == "STALE_SEQ",
    f"{st} {body}",
)

# ---------------------------------------------------------------------------
print("\n== duplicates survive a RULES_UPDATE ==")

s = sid()
post(start_event(s))
st, before, _ = post(login(s, 2, minute=10))
# A RULES_UPDATE changes the live ruleset...
rules_update = {
    "session_id": s,
    "seq": 3,
    "ts": ts(11),
    "received_at": ts(11),
    "type": "RULES_UPDATE",
    "rules": {
        "version": "R-2",
        "default": {"decision": "DECLINE", "reason": "SOMETHING"},
        "rules": [],
    },
}
st, _, _ = post(rules_update)
check("RULES_UPDATE ok", st == 200, f"{st}")
# ...but the stored answer for seq 2 must be replayed unchanged.
st, after, _ = post(login(s, 2, minute=10))
check(
    "duplicate after RULES_UPDATE replays the stored answer",
    st == 200 and after == before,
    f"{before} vs {after}",
)

# ---------------------------------------------------------------------------
print("\n== concurrent duplicates agree ==")

s = sid()
post(start_event(s))
out = []
threads = [threading.Thread(target=lambda: out.append(post(login(s, 2, minute=10)))) for _ in range(5)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check(
    "5 concurrent duplicates all 200 and identical",
    all(o[0] == 200 for o in out) and all(o[1] == out[0][1] for o in out),
    f"{[o[0] for o in out]}",
)

# ---------------------------------------------------------------------------
print("\n== session isolation ==")

a, b = sid(), sid()
post(start_event(a))
post(start_event(b))
st, _, _ = post(login(a, 2))
st2, body, _ = post(login(b, 2))
check("separate sessions both 200", st == 200 and st2 == 200, f"{st} {st2}")

# ---------------------------------------------------------------------------
print("\n== 422 COMPILATION_FAILED takes its seq's turn ==")

s = sid()
ev = start_event(s)
ev["config"]["rules"] = {"version": "R-x", "default": {"decision": "NOPE", "reason": "X"}, "rules": []}
st, body, _ = post(ev)
check(
    "bad ruleset -> 422 COMPILATION_FAILED",
    st == 422 and body.get("error") == "COMPILATION_FAILED",
    f"{st} {body}",
)
# A duplicate of the 422 replays it exactly.
st2, body2, _ = post(ev)
check("duplicate of 422 replays 422", st2 == 422 and body2 == body, f"{st2} {body2}")
# seq 2 still works: the 422 took seq 1's turn.
st3, body3, _ = post(login(s, 2))
check("seq 2 ok after 422 start", st3 == 200 and body3.get("decision") == "ACK", f"{st3} {body3}")

# ---------------------------------------------------------------------------
print("\n== summary ==")
print(f"{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
for f in FAILURES:
    print("  FAIL:", f)
sys.exit(1 if FAILURES else 0)
