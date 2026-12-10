"""Plays test nights against a Night Watch service and compares every graded field.

    python check.py http://localhost:8000                 everything
    python check.py http://localhost:8000 --only messy    nights whose name contains "messy"
    python check.py --self                                Night 0 against the reference engine, no service needed
"""
import argparse
import http.client
import ssl
import json
import random
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import nights
import rules
from oracle import MONEY, Night

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
TIMEOUT = 8
NIGHT0 = Path(__file__).resolve().parent.parent / "Night_Watch_Night_0.json"


class Client:
    def __init__(self, base):
        u = urlsplit(base)
        self.host, self.prefix = u.netloc, u.path.rstrip("/")
        # One shared context: building one per connection is slow enough to make a burst arrive late.
        tls = ssl.create_default_context() if u.scheme == "https" else None
        self.connect = (lambda timeout: http.client.HTTPSConnection(self.host, timeout=timeout, context=tls)) if tls else (
            lambda timeout: http.client.HTTPConnection(self.host, timeout=timeout))

    def call(self, method, path, payload=None, timeout=TIMEOUT):
        """Returns (status, body, seconds). Status 0 means timeout or connection failure."""
        data = None if payload is None else (payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)).encode()
        t0 = time.time()
        conn = self.connect(timeout)
        try:
            conn.request(method, self.prefix + path, data, {"Content-Type": "application/json"})
            r = conn.getresponse()
            raw = r.read()
            try:
                body = json.loads(raw)
            except ValueError:
                body = raw[:200].decode("utf-8", "replace")
            return r.status, body, time.time() - t0
        except (OSError, http.client.HTTPException) as e:
            return 0, f"{type(e).__name__}: {e}", time.time() - t0
        finally:
            conn.close()

    def decide(self, payload): return self.call("POST", "/decide", payload)


def eq(a, b):
    """Equal, with strict JSON types (true is not 1)."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(eq(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(eq, a, b))
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    return a == b


class Report:
    def __init__(self):
        self.ok, self.bad, self.fails, self.unclear = Counter(), Counter(), [], []
        self.slow = 0.0

    def check(self, area, good, where, what):
        (self.ok if good else self.bad)[area] += 1
        if not good:
            self.fails.append((area, where, what))


def grade(expected, unclear, got, rep, where, area):
    status, body, _ = got
    rep.check(area, status == 200, where, f"HTTP: expected 200, got {status} {body if status != 200 else ''}")
    if status != 200 or not isinstance(body, dict):
        if status == 200:
            rep.check(area, False, where, f"body is not a JSON object: {body!r}")
        return
    for f in ("decision", "reason_codes", "matched_rules", "actions", "balance_after"):
        if f not in expected:
            continue
        same = f in body and eq(body[f], expected[f])
        if not same and f in unclear:
            rep.unclear.append((where, f"{f}: reference guesses {expected[f]}, got {body.get(f)}"))
        else:
            rep.check(area, same, where, f"{f}: expected {expected[f]}, got {body.get(f, '<absent>')}")
    facts = body.get("facts") if isinstance(body.get("facts"), dict) else {}
    for k, v in expected.get("facts", {}).items():
        rep.check("facts", k in facts and eq(facts[k], v), where, f"fact {k}: expected {v}, got {facts.get(k, '<absent>')}")
    if "balance_after" in expected:
        rep.check("explanation", isinstance(body.get("explanation"), str) and body["explanation"] != "", where, "explanation missing")


def play(night, client, rep):
    """Send every step, then grade in seq order against the night as the service really played it."""
    first, label = {}, {}
    given_up = 0.0
    area = {"rush1": "concurrency", "rush2": "concurrency", "messy": "ordering"}.get(night.name, night.name.rstrip("0123456789"))
    area = "ordering" if area == "gaps" else area
    pool = ThreadPoolExecutor(40)

    def delayed(args):
        ev, delay = args
        time.sleep(delay)
        return client.decide(ev)

    for step in night.steps:
        kind, p = step[0], step[1]
        if kind == "send":
            evs = list(p)
            if step[2]:
                random.Random(night.name).shuffle(evs)
                delays = [0] * len(evs)
            else:
                delays = [0.1 * i / max(1, len(evs) - 1) for i in range(len(evs))]   # stagger of at most 100 ms
            for ev, got in zip(evs, pool.map(delayed, list(zip(evs, delays)))):
                rep.slow = max(rep.slow, got[2])
                if ev["seq"] in first:
                    rep.check("idempotency", got[0] == first[ev["seq"]][1][0] and eq(got[1], first[ev["seq"]][1][1]),
                              f"{night.name} seq {ev['seq']}", "duplicate inside a burst got a different answer")
                else:
                    first[ev["seq"]] = (ev, got)
            given_up = time.time()
            continue
        if kind == "late":
            time.sleep(max(0, given_up + 4.5 - time.time()))
            got, want = client.decide(p), (409, "STALE_SEQ")
            what, a = f"late copy of {p['type']}", "ordering"
        elif kind == "dup":
            got, orig = client.decide(p), first[p["seq"]][1]
            rep.check("idempotency", got[0] == orig[0] and eq(got[1], orig[1]), f"{night.name} seq {p['seq']}",
                      f"duplicate: first answer {orig[:2]}, now {got[:2]}")
            continue
        else:
            got, want = client.decide(p), (step[2], step[3])
            what, a = f"invalid event ({step[4]})", "idempotency" if step[2] == 409 else "validation"
        code = got[1].get("error") if isinstance(got[1], dict) else got[1]
        rep.check(a, (got[0], code) == want, f"{night.name}", f"{what}: expected {want}, got {(got[0], code)}")
    pool.shutdown()

    state = None
    for seq in sorted(first):
        ev, got = first[seq]
        where = f"{night.name} seq {seq} {ev['type']}"
        if state is None:
            state = Night(ev, rules.rules_of)
            expected, unclear = state.expect(ev)
        else:
            expected, unclear = state.expect(ev)
        grade(expected, unclear, got, rep, where, area)
        state.commit(ev, got[1] if got[0] == 200 else None)


def night0_events():
    data = json.loads(NIGHT0.read_text(encoding="utf-8"))
    rules.register_night0(data)
    return data


def self_check():
    """The reference engine must reproduce the official Night 0 answers."""
    rep, state = Report(), None
    for d in night0_events()["deliveries"]:
        ev, official = d["event"], d["body"]
        state = state or Night(ev, rules.rules_of)
        expected, _ = state.expect(ev)
        for k, v in official.items():
            if k != "explanation":
                rep.check("night0", eq(expected.get(k), v), f"seq {ev['seq']}", f"{k}: official {v}, reference {expected.get(k)}")
        state.commit(ev, official)
    return rep


def night0_night():
    """Night 0 under a fresh session id, with its official out-of-order wave."""
    n = nights.B.__new__(nights.B)
    n.name, n.steps = "night0", []
    sid, wave = f"CHK-night0-{random.randrange(16 ** 6):06x}", {}
    evs = [{**d["event"], "session_id": sid} for d in night0_events()["deliveries"]]
    by = {e["seq"]: e for e in evs}
    for e in evs:
        if e["seq"] == 3:
            n.send(by[4], by[3])
        elif e["seq"] != 4:
            n.send(e)
    return n


def show(rep, limit):
    print(f"\n{'area':<14}{'passed':>8}{'failed':>8}")
    for a in sorted(set(rep.ok) | set(rep.bad)):
        print(f"{a:<14}{rep.ok[a]:>8}{rep.bad[a]:>8}")
    if rep.slow:
        print(f"slowest reply in a wave: {rep.slow:.1f} s (limit {TIMEOUT} s)")
    for area, where, what in rep.fails[:limit]:
        print(f"\n[{area}] {where}\n    {what}")
    if len(rep.fails) > limit:
        print(f"\n... {len(rep.fails) - limit} more failures (use --max)")
    if rep.unclear:
        print(f"\nNOT COUNTED: {len(rep.unclear)} differences where several rules matched and the PDFs give no policy:")
        for where, what in rep.unclear[:10]:
            print(f"    {where}: {what}")
    print("\nRESULT:", "all checks passed" if not rep.fails else f"{len(rep.fails)} checks failed")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url", nargs="?")
    ap.add_argument("--only", default="")
    ap.add_argument("--self", action="store_true")
    ap.add_argument("--max", type=int, default=25)
    a = ap.parse_args()
    if a.self or not a.url:
        rep = self_check()
        show(rep, a.max)
        return bool(rep.fails)
    client, rep = Client(a.url), Report()
    status, body, _ = client.call("GET", "/health", timeout=90)
    rep.check("health", status == 200 and body == {"status": "ok"}, "/health", f"got {status} {body}")
    if not status:
        show(rep, a.max)
        return True
    todo = [n for n in [night0_night()] + nights.build() if a.only in n.name]
    reports = [Report() for _ in todo]
    errors = []

    def run(n, r):
        try:
            play(n, client, r)
        except Exception as e:   # a bug in the checker must never look like a pass
            errors.append(f"{n.name}: {type(e).__name__}: {e}")
    print(f"playing {len(todo)} nights at the same time ...")
    threads = [threading.Thread(target=run, args=x) for x in zip(todo, reports)]
    for t in threads: t.start()
    for t in threads: t.join()
    for r in reports:
        rep.ok += r.ok; rep.bad += r.bad; rep.fails += r.fails; rep.unclear += r.unclear
        rep.slow = max(rep.slow, r.slow)
    for e in errors:
        rep.check("CHECKER", False, "the checker itself crashed", e)
    show(rep, a.max)
    return bool(rep.fails)


if __name__ == "__main__":
    sys.exit(main())
