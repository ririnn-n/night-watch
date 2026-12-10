"""Scenario checks for the compile-ahead behaviour (sections 6-8).

Required scenarios:

  * a slow compile -> 422 COMPILATION_FAILED inside the time budget;
  * a failed compile -> 422 COMPILATION_FAILED;
  * events queued behind a RULES_UPDATE.

Plus: compilation starts before the event's turn, and a seq that has arrived
but is still compiling is never given up as a gap.

The service is started by this script with a stub LLM, so no network and no
API key are needed.

    python test_compile.py
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
PORT = int(os.environ.get("COMPILE_TEST_PORT", "8040"))

FAILURES = []
CHECKS = 0


def check(name, cond, detail=""):
    global CHECKS
    CHECKS += 1
    if not cond:
        FAILURES.append(f"{name}: {detail}")
        print(f"FAIL  {name}  {detail}")
    else:
        print(f"ok    {name}")


TS0 = "2026-12-10T22:30:00+06:00"
CUSTOMER = {
    "id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
    "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Dhaka",
}


def ts(offset_min):
    from datetime import datetime, timedelta, timezone

    base = datetime(2026, 12, 10, 22, 30, 0, tzinfo=timezone(timedelta(hours=6)))
    return (base + timedelta(minutes=offset_min)).strftime("%Y-%m-%dT%H:%M:%S+06:00")


def post(base, event, timeout=15):
    req = urllib.request.Request(
        base + "/decide", data=json.dumps(event).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read()), time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), time.time() - t0
    except Exception as e:
        return 0, {"_exc": repr(e)}, time.time() - t0


def start_event(session, rules, seq=1, minute=0):
    return {
        "session_id": session, "seq": seq, "ts": ts(minute), "received_at": ts(minute),
        "type": "SESSION_START",
        "config": {
            "night_start": TS0, "night_end": ts(330), "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
            "rules": rules,
        },
    }


def ruleset(texts, version="R-1", default=("APPROVE", "NONE")):
    return {
        "version": version,
        "default": {"decision": default[0], "reason": default[1]},
        "rules": [
            {"id": f"R-{i+1:02d}", "priority": (i + 1) * 10, "enabled": True, "text": t}
            for i, t in enumerate(texts)
        ],
    }


def rules_update(session, seq, minute, rules):
    return {
        "session_id": session, "seq": seq, "ts": ts(minute), "received_at": ts(minute),
        "type": "RULES_UPDATE", "rules": rules,
    }


def transfer(session, seq, minute, amount=5000):
    return {
        "session_id": session, "seq": seq, "ts": ts(minute), "received_at": ts(minute),
        "type": "TRANSFER", "customer": dict(CUSTOMER), "account_id": "A-1",
        "amount": amount, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
    }


def start_server(env_extra, port):
    """Start the service with the stub LLM and the given environment."""
    env = dict(os.environ)
    env["LLM_STUB_MODULE"] = "stub_llm"
    env.update(env_extra)
    proc = subprocess.Popen(
        [PY, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port),
         "--log-level", "warning"],
        cwd=HERE, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(100):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                if r.status == 200:
                    return proc, f"http://127.0.0.1:{port}"
        except Exception:
            time.sleep(0.2)
    proc.kill()
    raise RuntimeError("the service did not start")


def stop(proc):
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


# ===========================================================================
print("\n== scenario 1: a slow compile -> 422 COMPILATION_FAILED ==")

proc, base = start_server(
    {"STUB_DELAY_S": "3", "LLM_COMPILE_TIMEOUT_S": "1", "RULE_APPLY_TIMEOUT_S": "2"}, PORT
)
try:
    session = "S-" + uuid.uuid4().hex[:8]
    st, body, dt = post(base, start_event(session, ruleset(["Hold it when the amount is 1000 or more."])))
    check("a slow compile gives 422", st == 422, f"{st} {body}")
    check("a slow compile gives COMPILATION_FAILED",
          isinstance(body, dict) and body.get("error") == "COMPILATION_FAILED", body)
    check("a slow compile answers inside the budget", dt < 6.0, f"{dt:.2f}s")

    # The night still exists: the next event is processed normally.
    st, body, _ = post(base, transfer(session, 2, 10, 5000))
    check("the night survives a failed compile", st == 200, f"{st} {body}")
    check("with no rules the default decides",
          isinstance(body, dict) and body.get("decision") == "APPROVE", body)

    # A duplicate of the 422 replays it exactly.
    st2, body2, _ = post(base, start_event(session, ruleset(["Hold it when the amount is 1000 or more."])))
    check("a duplicate of the 422 replays the 422",
          st2 == 422 and body2.get("error") == "COMPILATION_FAILED", f"{st2} {body2}")
finally:
    stop(proc)

# ===========================================================================
print("\n== scenario 2: a failed compile -> 422 COMPILATION_FAILED ==")

proc, base = start_server({"STUB_FAIL": "1", "LLM_COMPILE_TIMEOUT_S": "5"}, PORT + 1)
try:
    session = "F-" + uuid.uuid4().hex[:8]
    st, body, dt = post(base, start_event(session, ruleset(["Hold it when the amount is 1000 or more."])))
    check("a failed compile gives 422", st == 422, f"{st} {body}")
    check("a failed compile gives COMPILATION_FAILED",
          isinstance(body, dict) and body.get("error") == "COMPILATION_FAILED", body)
    check("a failed compile is retried once, then answers quickly", dt < 6.0, f"{dt:.2f}s")

    st, body, _ = post(base, transfer(session, 2, 10, 5000))
    check("the night survives a failed compile", st == 200, f"{st} {body}")
finally:
    stop(proc)

# ===========================================================================
print("\n== scenario 3: events queued behind a RULES_UPDATE ==")

proc, base = start_server({"STUB_DELAY_S": "0", "LLM_COMPILE_TIMEOUT_S": "5"}, PORT + 2)
try:
    session = "Q-" + uuid.uuid4().hex[:8]
    st, body, _ = post(base, start_event(session, ruleset(["Hold it when the amount is 1000 or more."])))
    check("SESSION_START ok", st == 200, f"{st} {body}")

    st, body, dt = post(base, rules_update(session, 2, 5,
                                            ruleset(["Hold it when the amount is 5000 or more."], "R-2")))
    check("RULES_UPDATE ok", st == 200 and body.get("decision") == "ACK", f"{st} {body}")

    st, body, dt = post(base, transfer(session, 3, 10, 6000))
    check("the event behind the RULES_UPDATE is answered", st == 200, f"{st} {body}")
    check("and it is decided by the NEW rules",
          isinstance(body, dict) and body.get("decision") == "HOLD", body)
    check("the new ruleset is the live one",
          isinstance(body, dict) and body.get("matched_rules") == ["R-01"], body.get("matched_rules"))
finally:
    stop(proc)

# ===========================================================================
print("\n== scenario 4: a compiling seq is never given up as a gap ==")

proc, base = start_server(
    {"STUB_DELAY_S": "2", "LLM_COMPILE_TIMEOUT_S": "5", "RULE_APPLY_TIMEOUT_S": "6"}, PORT + 3
)
try:
    session = "G-" + uuid.uuid4().hex[:8]
    st, body, _ = post(base, start_event(session, ruleset(["Hold it when the amount is 1000 or more."])))
    check("SESSION_START ok", st == 200, f"{st} {body}")

    # The RULES_UPDATE and the money event behind it are sent together.  The
    # RULES_UPDATE has ARRIVED and is compiling; the money event waits
    # behind it.  The gap timeout is 1.5s, but a compiling seq is not a gap,
    # so it must not be given up.
    import threading

    out = {}

    def send(tag, event):
        out[tag] = post(base, event)

    threads = [
        threading.Thread(target=send, args=("ru", rules_update(
            session, 2, 5, ruleset(["Hold it when the amount is 5000 or more."], "R-2")))),
        threading.Thread(target=send, args=("money", transfer(session, 3, 10, 6000))),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ru_status, ru_body, ru_dt = out["ru"]
    money_status, money_body, money_dt = out["money"]
    check("the RULES_UPDATE is answered", ru_status == 200, f"{ru_status} {ru_body}")
    check("the event behind a compiling RULES_UPDATE is answered",
          money_status == 200, f"{money_status} {money_body}")
    check("the compiling RULES_UPDATE was not given up",
          isinstance(money_body, dict) and money_body.get("decision") == "HOLD", money_body)
    check("the money event waited for the compile", money_dt > 1.0, f"{money_dt:.2f}s")
finally:
    stop(proc)

# ===========================================================================
print("\n== scenario 5: compilation starts before the event's turn ==")

proc, base = start_server({"STUB_DELAY_S": "0", "LLM_COMPILE_TIMEOUT_S": "5"}, PORT + 4)
try:
    session = "A-" + uuid.uuid4().hex[:8]
    st, body, _ = post(base, start_event(session, ruleset(["Hold it when the amount is 1000 or more."])))
    check("SESSION_START ok", st == 200, f"{st} {body}")

    # seq 2 never arrives; seq 3 is a RULES_UPDATE.  It must start compiling
    # immediately, then wait for seq 2 to be given up.
    st, body, dt = post(base, rules_update(session, 3, 5,
                                            ruleset(["Hold it when the amount is 5000 or more."], "R-2")))
    check("a RULES_UPDATE behind a gap still compiles and answers",
          st == 200 and body.get("decision") == "ACK", f"{st} {body}")
    check("it waited for the gap to be given up", dt >= 1.0, f"{dt:.2f}s")

    st, body, _ = post(base, transfer(session, 4, 10, 6000))
    check("the RULES_UPDATE's rules are live",
          isinstance(body, dict) and body.get("decision") == "HOLD", body)
finally:
    stop(proc)

# ===========================================================================
print("\n== summary ==")
print(f"{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
for f in FAILURES:
    print("  FAIL:", f)
sys.exit(1 if FAILURES else 0)
