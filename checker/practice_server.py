"""A small local server used only to prove that check.py works. NOT for submission:
it recognises only the rule texts in rules.py and cannot read new English.

    python practice_server.py [port] [bug]     bug: one of BUGS, planted on purpose"""
import json
import re
import sys
import threading
import time
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import check
import nights  # noqa: F401  (registers the rule texts)
import oracle
import rules

BUGS = ("window", "include_current", "capacity", "hold_free", "frozen_credit", "dup", "order", "stale", "bool_amount", "reset_history")
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
BUG = sys.argv[2] if len(sys.argv) > 2 else ""
assert BUG in ("",) + BUGS, f"unknown bug {BUG}"
check.night0_events()

S, I, BOOL, OBJ = str, int, bool, dict
CUST = {"id": S, "segment": {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"},
        "age_band": {"18-25", "26-35", "36-45", "46-59", "60+"}, "account_age_days": I, "last_active_days": I,
        "avg_monthly_out": I, "home_geo": S}
MON = {"customer": CUST, "account_id": S, "amount": "amount"}
PARTY = {"account_id": S, "bank": S, "name": S}
TYPES = {
    "ANALYST_VERDICT": {"ref_seq": I, "verdict": {"FRAUD", "LEGIT"}}, "BENEFICIARY_ADD": {"customer": CUST, "beneficiary": PARTY},
    "BILL_PAY": {**MON, "biller_category": S},
    "CARD_TXN": {**MON, "card_id": S, "entry_mode": {"ONLINE", "POS"}, "merchant": {"id": S, "category": S, "country": S}},
    "DEVICE_CHANGE": {"customer": CUST, "old_device_id": S, "new_device_id": S},
    "LOGIN": {"customer": CUST, "device_id": S, "geo": S, "success": BOOL}, "MFS_CASHOUT": {**MON, "agent_id": S, "geo": S},
    "PASSWORD_RESET": {"customer": CUST, "device_id": S, "method": S}, "REMITTANCE_IN": {**MON, "source_country": S},
    "RULES_UPDATE": {"rules": OBJ}, "SALARY_CREDIT": {**MON, "source": S}, "SESSION_END": {}, "SESSION_START": {"config": OBJ},
    "SIM_SWAP": {"customer": CUST},
    "TRANSFER": {**MON, "rail": {"NPSB", "BEFTN", "RTGS", "INTERNAL"}, "device_id": S, "geo": S, "counterparty": {**PARTY, "first_seen": "day"}}}


class Bad(Exception):
    pass


def shape(obj, spec):
    for k, t in spec.items():
        v = obj.get(k)
        if v is None:
            if t == "day" and k in obj:
                continue
            raise Bad("MISSING_FIELD")
        if isinstance(t, dict):
            if not isinstance(v, dict): raise Bad("INVALID_FIELD")
            shape(v, t)
        elif isinstance(t, set): good = isinstance(v, str) and v in t
        elif t == "amount": good = isinstance(v, int) and (BUG == "bool_amount" or not isinstance(v, bool)) and v > 0
        elif t == "ts": good = isinstance(v, str) and bool(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+06:00", v)) and parses(datetime, v)
        elif t == "day": good = isinstance(v, str) and bool(re.fullmatch(r"\d{4}-\d\d-\d\d", v)) and parses(date, v)
        else: good = isinstance(v, t) and not (t is int and isinstance(v, bool))
        if not isinstance(t, dict) and not good:
            raise Bad("INVALID_FIELD")


def parses(cls, v):
    try:
        cls.fromisoformat(v)
        return True
    except ValueError:
        return False


class Session:
    def __init__(self, start):
        self.night, self.next, self.seen, self.answers = oracle.Night(start, rules.rules_of), 1, {}, {}
        self.accounts = set(self.night.balance)
        self.cond, self.waiting, self.gap_since = threading.Condition(), {}, None

    def run(self, ev):
        n = self.night
        if BUG == "reset_history" and ev["type"] == "RULES_UPDATE": n.history.clear()
        body, _ = n.expect(ev)
        if BUG == "frozen_credit" and ev["type"] in oracle.MONEY_IN and ev["account_id"] in n.frozen:
            body["balance_after"] -= ev["amount"]
            n.balance[ev["account_id"]] -= ev["amount"]
        if "balance_after" in body: body["explanation"] = f"{body['decision']} by {body['matched_rules'] or 'pipeline'}"
        n.commit(ev, body)
        if BUG == "capacity" and ev["type"] == "ANALYST_VERDICT": n.used = {k: max(0, v - 1) for k, v in n.used.items()}
        if BUG == "hold_free" and body["decision"] == "HOLD":
            n.balance[ev["account_id"]] += ev["amount"]
            body["balance_after"] += ev["amount"]
        self.answers[ev["seq"]] = body

    def decide(self, ev):
        seq = ev["seq"]
        with self.cond:
            if seq in self.seen:
                if self.seen[seq] != ev: return 409, {"error": "PAYLOAD_MISMATCH"}
                while seq not in self.answers: self.cond.wait(.05)
                if BUG == "dup" and ev["type"] in oracle.MONEY: return 200, self.night.expect(ev)[0]
                return 200, self.answers[seq]
            if seq < self.next and BUG != "order": return (200, dict(oracle.ACK)) if BUG == "stale" else (409, {"error": "STALE_SEQ"})
            self.seen[seq] = ev
            if BUG == "order":
                self.run(ev)
                return 200, self.answers[seq]
            self.waiting[seq] = ev
            while seq not in self.answers:
                while self.next in self.waiting:
                    self.run(self.waiting.pop(self.next))
                    self.next, self.gap_since = self.next + 1, None
                    self.cond.notify_all()
                if seq in self.answers: break
                self.gap_since = self.gap_since or time.monotonic()
                if time.monotonic() - self.gap_since >= 1.5: self.next, self.gap_since = min(self.waiting), None
                else: self.cond.wait(.05)
            return 200, self.answers[seq]


SESSIONS, LOCK = {}, threading.Lock()


def decide(raw):
    try:
        ev = json.loads(raw)
    except ValueError:
        return 400, {"error": "MALFORMED_JSON"}
    if not isinstance(ev, dict): return 400, {"error": "MALFORMED_JSON"}
    try:
        shape(ev, {"session_id": S, "seq": I, "type": S, "ts": "ts", "received_at": "ts"})
        if ev["seq"] < 1 or not isinstance(ev.get("memo") or "", str): raise Bad("INVALID_FIELD")
        if ev["type"] not in TYPES: raise Bad("UNKNOWN_TYPE")
        shape(ev, TYPES[ev["type"]])
        with LOCK:
            s = SESSIONS.get(ev["session_id"])
            if s is None:
                if ev["type"] != "SESSION_START": raise Bad("UNKNOWN_SESSION")
                s = SESSIONS[ev["session_id"]] = Session(ev)
        if ev["type"] in oracle.MONEY:
            need = {ev["account_id"]} | ({ev["counterparty"]["account_id"]} if ev.get("rail") == "INTERNAL" else set())
            if not need <= s.accounts: raise Bad("UNKNOWN_ACCOUNT")
    except Bad as e:
        return 400, {"error": str(e)}
    return s.decide(ev)


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self): self.reply(200, {"status": "ok"})
    def do_POST(self): self.reply(*decide(self.rfile.read(int(self.headers["Content-Length"]))))
    def log_message(self, *a): pass


class Server(ThreadingHTTPServer):
    request_queue_size = 256
    daemon_threads = True


# Planted mistakes inside the reference engine, only for this process.
if BUG == "include_current":
    oracle.F["payers_60m"] = oracle.F["payers_60m"][:5] + (True, None)
if BUG == "window":
    real = oracle.feature
    def feature(name, ev, history):
        f = oracle.F[name]
        edge = [e for e in history if f[4] is None or (oracle.ts(ev) - oracle.ts(e)).total_seconds() != f[4] * 60]
        return real(name, ev, edge)
    oracle.feature = feature

if __name__ == "__main__":
    print(f"practice server on http://127.0.0.1:{PORT}" + (f" with planted bug: {BUG}" if BUG else ""), flush=True)
    Server(("127.0.0.1", PORT), Handler).serve_forever()
