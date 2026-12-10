#!/usr/bin/env python3
"""Replay a Night Watch night file against your service and diff every graded field.

usage:  python replay.py http://localhost:8000 problem_set/Night_Watch_Night_0.json [--fresh] [--dups]
  --fresh  rewrite session_id with a random suffix so you can re-run without restarting the server
  --dups   after the night, resend every event once more and expect the exact same response (idempotency)
Stdlib only.
"""
import json, sys, time, threading, urllib.request, urllib.error, uuid

def post(base, event, timeout=8):
    data = json.dumps(event).encode()
    req = urllib.request.Request(base.rstrip("/") + "/decide", data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except Exception as e:  # timeout / down
        return 0, {"_exc": repr(e)}, time.time() - t0
    try:
        body = json.loads(raw)
    except Exception:
        body = {"_raw": raw[:200].decode(errors="replace")}
    return status, body, time.time() - t0

def diff(exp_status, exp_body, got_status, got_body):
    errs = []
    if exp_status != got_status:
        return [f"status expected {exp_status} got {got_status} body={got_body}"]
    if exp_status != 200:
        if exp_body.get("error") != got_body.get("error"):
            errs.append(f"error expected {exp_body.get('error')} got {got_body.get('error')}")
        return errs
    for k in ("decision", "reason_codes", "matched_rules", "actions"):
        if exp_body.get(k) != got_body.get(k):
            errs.append(f"{k}: expected {exp_body.get(k)} got {got_body.get(k)}")
    if exp_body.get("balance_after") is not None and exp_body.get("balance_after") != got_body.get("balance_after"):
        errs.append(f"balance_after: expected {exp_body['balance_after']} got {got_body.get('balance_after')}")
    for name, val in (exp_body.get("facts") or {}).items():
        gv = (got_body.get("facts") or {}).get(name)
        if gv != val or type(gv) != type(val):
            errs.append(f"fact {name}: expected {val!r} got {gv!r}")
    return errs

def main():
    base, path = sys.argv[1], sys.argv[2]
    fresh, dups = "--fresh" in sys.argv, "--dups" in sys.argv
    night = json.load(open(path, encoding="utf-8"))
    deliveries = night["deliveries"]
    suffix = "-" + uuid.uuid4().hex[:6] if fresh else ""
    for d in deliveries:
        d["event"]["session_id"] += suffix

    ooo_orders = [w["order"] for w in night.get("waves", []) if w.get("kind") == "ooo"]
    results, i, n_ooo = [], 0, 0
    while i < len(deliveries):
        d = deliveries[i]
        if d["wave"] != "ooo":
            s, b, dt = post(base, d["event"])
            results.append((d, s, b, dt)); i += 1; continue
        group = []
        while i < len(deliveries) and deliveries[i]["wave"] == "ooo":
            group.append(deliveries[i]); i += 1
        order = ooo_orders[n_ooo] if n_ooo < len(ooo_orders) else [g["event"]["seq"] for g in group][::-1]
        n_ooo += 1
        by_seq = {g["event"]["seq"]: g for g in group}
        out, threads = {}, []
        def run(g):
            out[g["event"]["seq"]] = post(base, g["event"])
        for sq in order:
            t = threading.Thread(target=run, args=(by_seq[sq],)); t.start(); threads.append(t)
            time.sleep(0.03)  # stagger <= 100 ms like the grader
        for t in threads: t.join()
        for g in group:
            s, b, dt = out[g["event"]["seq"]]
            results.append((g, s, b, dt))

    bad = 0
    for d, s, b, dt in results:
        e = d["event"]
        errs = diff(d["status"], d["body"], s, b)
        tag = "OK  " if not errs else "FAIL"
        print(f"{tag} seq={e['seq']:>3} {e['type']:<15} {dt*1000:6.0f} ms")
        for x in errs:
            print("      -", x)
        bad += bool(errs)

    if dups:
        print("\n-- duplicates (must repeat the FIRST answer exactly) --")
        for d, s, b, _ in results:
            s2, b2, _ = post(base, d["event"])
            ok = (s2 == s and b2 == b)
            print(("OK  " if ok else "FAIL"), "dup seq", d["event"]["seq"])
            bad += (not ok)
            if not ok:
                print("   first:", s, b, "\n   again:", s2, b2)

    print(f"\n{len(results) - bad if not dups else 'see above'} / {len(results)} events fully matched" if not dups else f"\nfailures: {bad}")
    sys.exit(1 if bad else 0)

if __name__ == "__main__":
    main()
