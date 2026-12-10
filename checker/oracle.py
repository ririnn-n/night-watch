"""Reference engine written from the two PDFs. Handles one night, events fed in seq order.
PS = Problem Statement, RL = Rule Language."""
import unicodedata
from datetime import datetime, date

MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY = MONEY_IN | MONEY_OUT
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
RANK = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}

OUT, TR, CASH = MONEY_OUT, {"TRANSFER"}, {"MFS_CASHOUT"}
CARD, BILL, LOGIN = {"CARD_TXN"}, {"BILL_PAY"}, {"LOGIN"}
ACC, CUS, CRD, DEV, PAY = "account_id", "customer.id", "card_id", "device_id", "counterparty.account_id"


def ts(e): return datetime.fromisoformat(e["ts"])


def path(obj, p):
    for k in p.split("."):
        if not isinstance(obj, dict) or obj.get(k) is None:
            return None
        obj = obj[k]
    return obj


failed = lambda e: e["success"] is False
worked = lambda e: e["success"] is True

# name: (aggregate, value path, event types, key, window minutes, current event counts, filter)
F = {
    "agents_90m": ("distinct", "agent_id", CASH, ACC, 90, True, None),
    "bills_20m": ("count", None, BILL, ACC, 20, False, None),
    "card_30m": ("count", None, CARD, CRD, 30, False, None),
    "card_cnt_5m": ("count", None, CARD, CRD, 5, False, None),
    "card_count_10m": ("count", None, CARD, CRD, 10, False, None),
    "card_max_120m": ("max", "amount", CARD, CRD, 120, True, None),
    "card_max_30m": ("max", "amount", CARD, CRD, 30, False, None),
    "card_txn_15m": ("count", None, CARD, CRD, 15, False, None),
    "cash_count_60m": ("count", None, CASH, CUS, 60, False, None),
    "cash_max_45m": ("max", "amount", CASH, ACC, 45, False, None),
    "cashouts_10m": ("count", None, CASH, ACC, 10, False, None),
    "cp_senders_30m": ("distinct", "account_id", TR, PAY, 30, True, None),
    "cust_amt_60m": ("sum", "amount", TR | LOGIN, CUS, 60, False, None),
    "dev_big_60m": ("count", None, TR | CASH, DEV, 60, False, lambda e: e["amount"] >= 10000),
    "dev_fail_30m": ("count", None, LOGIN, DEV, 30, False, failed),
    "dev_people_60m": ("distinct", "customer.id", LOGIN | TR, DEV, 60, False, None),
    "devices_60m": ("distinct", "device_id", LOGIN, CUS, 60, False, None),
    "failed_25m": ("count", None, LOGIN, CUS, 25, False, failed),
    "last_memo": ("last", "memo", TR, ACC, None, False, None),
    "last_out_memo": ("last", "memo", TR | CASH, ACC, None, False, None),
    "last_reset_method": ("last", "method", {"PASSWORD_RESET"}, CUS, None, False, None),
    "mins_since_device_change": ("since", None, {"DEVICE_CHANGE"}, CUS, None, False, None),
    "mins_since_fail": ("since", None, LOGIN, CUS, None, False, failed),
    "mins_since_login": ("since", None, LOGIN, CUS, None, False, worked),
    "mins_since_out": ("since", None, OUT, ACC, None, False, None),
    "mins_since_reset": ("since", None, {"PASSWORD_RESET"}, CUS, None, False, None),
    "mins_since_sim_swap": ("since", None, {"SIM_SWAP"}, CUS, None, False, None),
    "new_device": ("last", "new_device_id", {"DEVICE_CHANGE"}, CUS, None, False, None),
    "out_cnt_60m": ("count", None, OUT, ACC, 60, False, None),
    "out_new_sum_90m": ("sum", "amount", TR, ACC, 90, False,
                        lambda e: e["counterparty"].get("first_seen") is None),
    "out_sum_30m_inc": ("sum", "amount", OUT, ACC, 30, True, None),
    "payers_60m": ("distinct", "account_id", TR, PAY, 60, False, None),
    "senders_15m": ("distinct", "account_id", TR, PAY, 15, True, None),
    "senders_to_cp_60m": ("distinct", "account_id", TR, PAY, 60, True, None),
    "small_card_10m": ("count", None, CARD, CRD, 10, False, lambda e: e["amount"] <= 100),
    "tr_max_60m": ("max", "amount", TR, ACC, 60, False, None),
}
for n in (20, 30, 45, 60): F[f"failed_logins_{n}m"] = ("count", None, LOGIN, CUS, n, False, failed)
for n in (10, 15, 20, 25, 30): F[f"out_count_{n}m"] = ("count", None, OUT, ACC, n, False, None)
for n in (15, 30, 60, 90): F[f"out_sum_{n}m"] = ("sum", "amount", OUT, ACC, n, False, None)

BUILTIN = {"account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
           "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
           "counterparty.mins_since_beneficiary_add"}


def graded_fact(name): return name in BUILTIN or (name.startswith("f.") and name[2:] in F)


def feature(name, ev, history):
    agg, val, types, key, win, inc, flt = F[name]
    k = path(ev, key)
    if k is None:
        return None
    t = ts(ev)
    hits = [e for e in history + ([ev] if inc else [])
            if e["type"] in types and path(e, key) == k and (flt is None or flt(e))
            and (win is None or (t - ts(e)).total_seconds() <= win * 60)]
    if agg == "count":
        return len(hits)
    if agg == "since":
        return int((t - ts(hits[-1])).total_seconds() // 60) if hits else None
    if agg == "last":
        return path(hits[-1], val) if hits else None
    vals = [v for v in (path(e, val) for e in hits) if v is not None]
    if agg == "sum":
        return sum(vals)
    if agg == "max":
        return max(vals) if vals else None
    return len(set(vals))


def is_num(x): return isinstance(x, (int, float)) and not isinstance(x, bool)


def same(a, b):
    if is_num(a) and is_num(b):
        return a == b
    return type(a) is type(b) and a == b


def leaf(v, op, want):
    """RL 1.4: every operator except is_missing is false on a missing or mistyped fact."""
    if op == "is_missing":
        return v is None
    if v is None:
        return False
    same_type = (is_num(v) and is_num(want)) or type(v) is type(want)
    if op == "eq":
        return same(v, want)
    if op == "neq":
        return same_type and not same(v, want)
    if op in ("gt", "gte", "lt", "lte"):
        if not (is_num(v) and is_num(want)):
            return False
        return {"gt": v > want, "gte": v >= want, "lt": v < want, "lte": v <= want}[op]
    if op == "in":
        return any(same(v, x) for x in want)
    if op == "not_in":
        return not any(same(v, x) for x in want)
    if op == "contains_any":
        norm = lambda s: unicodedata.normalize("NFC", s).lower()
        return isinstance(v, str) and any(norm(x) in norm(v) for x in want)
    raise ValueError(op)


def holds(c, get):
    if "all" in c: return all(holds(x, get) for x in c["all"])
    if "any" in c: return any(holds(x, get) for x in c["any"])
    if "not" in c: return not holds(c["not"], get)
    return leaf(get(c["fact"]), c["op"], c.get("value"))


def facts_read(c):
    for k in ("all", "any"):
        if k in c: return set().union(*(facts_read(x) for x in c[k]))
    return facts_read(c["not"]) if "not" in c else {c["fact"]}


class Night:
    """rules_of(ruleset) must give {rule id: {"when","then","stop"}}."""

    def __init__(self, start, rules_of):
        cfg = start["config"]
        self.balance = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
        self.capacity = cfg["hold_capacity_per_hour"]
        self.rules_of = rules_of
        self.frozen, self.fraudsters, self.used = set(), set(), {}
        self.history, self.by_seq, self.open_holds = [], {}, {}
        self.load(cfg["rules"])

    def load(self, rs):
        exact = self.rules_of(rs)
        self.default = rs["default"]
        self.rules = [(r["id"], exact[r["id"]]) for r in
                      sorted(rs["rules"], key=lambda r: (r["priority"], r["id"])) if r["enabled"]]

    def fact(self, name, ev):
        if name.startswith("event."):
            return path(ev, name[6:])
        if name.startswith("f."):
            return feature(name[2:], ev, self.history) if name[2:] in F else None
        if name not in BUILTIN:
            return None
        cp = ev.get("counterparty") if ev["type"] == "TRANSFER" else None
        if name == "account.balance": return self.balance[ev["account_id"]]
        if name == "txn.hour": return ts(ev).hour
        if name == "txn.geo_is_home":
            return None if ev.get("geo") is None else ev["geo"] == ev["customer"]["home_geo"]
        if name == "txn.amount_pct_of_monthly_avg":
            return ev["amount"] * 100 // max(1, ev["customer"]["avg_monthly_out"])
        if cp is None:
            return None
        if name == "counterparty.is_new": return cp["first_seen"] is None
        if name == "counterparty.confirmed_fraud": return cp["account_id"] in self.fraudsters
        if name == "counterparty.first_seen_days":
            return None if cp["first_seen"] is None else \
                (ts(ev).date() - date.fromisoformat(cp["first_seen"])).days
        adds = [e for e in self.history if e["type"] == "BENEFICIARY_ADD"
                and e["customer"]["id"] == ev["customer"]["id"]
                and e["beneficiary"]["account_id"] == cp["account_id"]]
        return int((ts(ev) - ts(adds[-1])).total_seconds() // 60) if adds else None

    def expect(self, ev):
        """The correct answer, without changing state. Returns (body, unclear) where unclear is
        the set of fields the PDFs do not define for this event (several rules matched)."""
        if ev["type"] not in MONEY:
            return dict(ACK), set()
        acc, amt = ev["account_id"], ev["amount"]
        bal = self.balance[acc]
        ans = lambda d, r, b, m=(), a=(): {"decision": d, "reason_codes": list(r), "matched_rules": list(m),
                                           "actions": list(a), "balance_after": b}
        if ev["type"] in MONEY_IN: return ans("APPROVE", ["NONE"], bal + amt), set()
        if acc in self.frozen: return ans("DECLINE", ["ACCOUNT_FROZEN"], bal), set()
        if bal < amt: return ans("DECLINE", ["INSUFFICIENT_FUNDS"], bal), set()

        cache = {}
        def get(n):
            if n not in cache: cache[n] = self.fact(n, ev)
            return cache[n]
        matched = []
        for rid, r in self.rules:
            if holds(r["when"], get):
                matched.append((rid, r))
                if r["stop"]: break
        unclear = set()
        if matched:
            decision = max((r["then"]["decision"] for _, r in matched), key=RANK.get)
            reasons = list(dict.fromkeys(r["then"]["reason"] for _, r in matched
                                         if r["then"]["reason"] != "NONE")) or ["NONE"]
            if len({r["then"]["decision"] for _, r in matched}) > 1: unclear |= {"decision", "reason_codes"}
            if len(matched) > 1 and reasons != ["NONE"]: unclear.add("reason_codes")
        else:
            decision, reasons = self.default["decision"], [self.default["reason"]]
        if decision == "HOLD" and self.used.get(ev["ts"][:13], 0) >= self.capacity:
            decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
        actions = []
        if decision == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"].get("freeze")
                                         for _, r in matched):
            actions = [{"type": "FREEZE", "account_id": acc}]
        body = ans(decision, reasons, bal if decision == "DECLINE" else bal - amt, [i for i, _ in matched], actions)
        names = set().union(set(), *(facts_read(r["when"]) for _, r in self.rules))
        body["facts"] = {n: get(n) for n in sorted(names) if graded_fact(n)}
        if "decision" in unclear: unclear |= {"actions", "balance_after"}
        return body, unclear

    def commit(self, ev, answer):
        """Apply the event with the answer really given (PS 11: graded against your own night)."""
        t = ev["type"]
        answer = answer if isinstance(answer, dict) else {}
        decision = answer.get("decision")
        if t == "RULES_UPDATE":
            self.load(ev["rules"])
        elif t in MONEY_IN:
            if decision == "APPROVE": self.balance[ev["account_id"]] += ev["amount"]
        elif t in MONEY_OUT:
            if decision in ("APPROVE", "HOLD"): self.balance[ev["account_id"]] -= ev["amount"]
            if decision == "APPROVE": self.credit_internal(ev)
            if decision == "HOLD":
                self.open_holds[ev["seq"]] = ev
                self.used[ev["ts"][:13]] = self.used.get(ev["ts"][:13], 0) + 1
            if answer.get("actions"): self.frozen.add(ev["account_id"])
        elif t == "ANALYST_VERDICT":
            held = self.open_holds.pop(ev["ref_seq"], None)
            if held and ev["verdict"] == "FRAUD": self.balance[held["account_id"]] += held["amount"]
            if held and ev["verdict"] == "LEGIT": self.credit_internal(held)
            ref = self.by_seq.get(ev["ref_seq"])
            if ref and ref["type"] == "TRANSFER" and ev["verdict"] == "FRAUD":
                self.fraudsters.add(ref["counterparty"]["account_id"])
        self.history.append(ev)
        self.by_seq[ev["seq"]] = ev

    def credit_internal(self, ev):
        if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL":
            self.balance[ev["counterparty"]["account_id"]] += ev["amount"]
