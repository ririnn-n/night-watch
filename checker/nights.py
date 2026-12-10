"""Test nights. A night is a list of steps:
  ("send", [events], shuffle)             sent together, then wait for every reply
  ("dup", ev)                             same payload again -> same answer as the first time
  ("late", ev)                            sent 4.5 s after its slot was given up -> 409 STALE_SEQ
  ("bad", payload, status, code, label)   must be rejected and change nothing"""
import copy
import random
from datetime import datetime, timedelta, timezone

from rules import *

BD = timezone(timedelta(hours=6))
PEOPLE = {
    1: dict(segment="SALARIED", age_band="26-35", avg_monthly_out=30000, home_geo="Rajshahi", account_age_days=1460, last_active_days=1),
    2: dict(segment="ELDERLY", age_band="60+", avg_monthly_out=0, home_geo="Dhaka", account_age_days=2000, last_active_days=400),
    3: dict(segment="STUDENT", age_band="18-25", avg_monthly_out=9999, home_geo="Khulna", account_age_days=200, last_active_days=0)}


class B:
    """Builds one night. ts always moves forward. All nights reuse the same account ids on purpose."""

    def __init__(self, name, rules, balances=(80000, 80000, 80000), capacity=50, start="2026-12-10T22:00:00+06:00"):
        self.name, self.steps, self.seq = name, [], 0
        self.t = datetime.fromisoformat(start)
        self.sid = f"CHK-{name}-{random.randrange(16 ** 6):06x}"
        self.start = self.ev("SESSION_START", 0, config={
            "night_start": start, "night_end": "2026-12-11T05:00:00+06:00", "hold_capacity_per_hour": capacity,
            "gap_timeout_ms": 1500, "rules": rules, "accounts": [
                {"account_id": f"A-{i + 1}", "customer_id": f"C-{i + 1}", "balance": b} for i, b in enumerate(balances)]})
        self.send(self.start)

    def ev(self, type_, wait=60, who=None, **kw):
        self.seq += 1
        self.t += timedelta(seconds=wait)
        fmt = lambda t: t.astimezone(BD).isoformat(timespec="seconds")
        e = {"session_id": self.sid, "seq": self.seq, "type": type_, "ts": fmt(self.t),
             "received_at": fmt(self.t + timedelta(seconds=self.seq * 7 % 40))}
        if who:
            e["customer"] = {"id": f"C-{who}", **PEOPLE[who]}
        return {**e, **kw}

    def send(self, *evs, shuffle=False): self.steps.append(("send", list(evs), shuffle))
    def dup(self, e): self.steps.append(("dup", e))
    def late(self, e): self.steps.append(("late", e))
    def bad(self, payload, status, code, label): self.steps.append(("bad", payload, status, code, label))

    def transfer(self, who, amount, to="X-1", rail="NPSB", first=None, memo=None, dev="D-1", geo="Dhaka", wait=60):
        return self.ev("TRANSFER", wait, who, account_id=f"A-{who}", amount=amount, rail=rail, device_id=dev, geo=geo, memo=memo,
                       counterparty={"account_id": to, "bank": "Eastern Bank", "name": "Payee", "first_seen": first})

    def cash(self, who, amount, agent="AG-1", memo=None, geo="Dhaka", wait=60):
        return self.ev("MFS_CASHOUT", wait, who, account_id=f"A-{who}", amount=amount, agent_id=agent, geo=geo, memo=memo)

    def card(self, who, amount, card=None, country="BD", cat="GROCERY", mode="ONLINE", wait=60):
        return self.ev("CARD_TXN", wait, who, account_id=f"A-{who}", amount=amount, card_id=card or f"K-{who}", entry_mode=mode,
                       merchant={"id": "M-1", "category": cat, "country": country})

    def bill(self, who, amount, cat="ELECTRICITY", wait=60):
        return self.ev("BILL_PAY", wait, who, account_id=f"A-{who}", amount=amount, biller_category=cat)

    def salary(self, who, amount, wait=60): return self.ev("SALARY_CREDIT", wait, who, account_id=f"A-{who}", amount=amount, source="Acme")
    def remit(self, who, amount, wait=60): return self.ev("REMITTANCE_IN", wait, who, account_id=f"A-{who}", amount=amount, source_country="SA")
    def login(self, who, ok=True, dev="D-1", wait=60): return self.ev("LOGIN", wait, who, device_id=dev, geo="Dhaka", success=ok)
    def verdict(self, e, v, wait=60): return self.ev("ANALYST_VERDICT", wait, ref_seq=e if isinstance(e, int) else e["seq"], verdict=v)
    def update(self, rs, wait=60): return self.ev("RULES_UPDATE", wait, rules=rs)

    def end(self):
        self.send(self.ev("SESSION_END"))
        return self


def ledger():
    n = B("ledger", ruleset("L", [FREEZE_BIG, DECLINE_FRAUDSTER, DECLINE_SCAM, HOLD_MID]))

    def s(e):
        n.send(e)
        return e
    s(n.transfer(1, 500, "A-2", "INTERNAL"))                       # credited at once
    h1 = s(n.transfer(1, 20000, "A-2", "INTERNAL")); s(n.bill(2, 1))   # held: not credited yet
    s(n.verdict(h1, "LEGIT")); s(n.bill(2, 2))                     # now credited
    s(n.verdict(h1, "FRAUD")); s(n.bill(1, 3))                     # already resolved: no money effect
    s(n.transfer(1, 10, "A-2", "INTERNAL"))                        # but the payee is now a confirmed fraudster
    h2 = s(n.cash(1, 30000)); s(n.bill(1, 4))
    s(n.verdict(h2, "FRAUD")); s(n.bill(1, 5)); s(n.verdict(h2, "FRAUD")); s(n.bill(1, 6))
    d = s(n.transfer(2, 400, "X-9", memo="Lottery prize")); s(n.verdict(d, "FRAUD"))   # declined, still confirms the payee
    s(n.transfer(3, 50, "X-9")); s(n.transfer(3, 50, "X-8"))
    s(n.verdict(999, "FRAUD")); s(n.verdict(1, "FRAUD"))           # future and non-money: no effect
    s(n.bill(3, 900000)); h3 = s(n.bill(3, 40000)); s(n.card(3, 45000))   # reserved money is not available
    s(n.transfer(1, 50000, "X-5")); s(n.bill(1, 10))               # freeze, then declined
    s(n.salary(1, 7000)); s(n.remit(1, 1)); s(n.bill(1, 10))       # money in still lands in a frozen account
    s(n.transfer(2, 100, "A-1", "INTERNAL")); s(n.bill(1, 900000))   # frozen is checked before funds
    s(n.verdict(h3, "LEGIT")); s(n.bill(3, 39900)); s(n.bill(3, 99)); s(n.login(3))
    s(n.ev("PASSWORD_RESET", 60, 3, device_id="D-1", method="SMS_OTP"))
    return n.end()


def capacity():
    n = B("capacity", ruleset("C", [HOLD_MID]), capacity=2, start="2026-12-10T22:50:00+06:00")
    a, b, c = n.bill(1, 1000), n.bill(1, 1000), n.bill(2, 1000)
    for e in (a, b, c, n.verdict(a, "FRAUD"), n.bill(1, 2000)):    # 3rd hold is over capacity; a verdict gives none back
        n.send(e)
    n.send(n.bill(1, 3000, wait=240)); n.send(n.bill(1, 1500, wait=59)); n.send(n.bill(1, 1500, wait=1))   # 22:59:59, then 23:00:00
    n.send(n.transfer(1, 1200, "A-3", "INTERNAL")); n.send(n.transfer(2, 1300, "A-3", "INTERNAL"))
    n.send(n.bill(3, 5)); n.send(n.bill(1, 1600, wait=3600))
    return n.end()


def rush(i):
    n = B(f"rush{i}", ruleset("U", [FREEZE_BIG, OK_STOP, HOLD_MID]), balances=(20000, 500, 0), capacity=4)
    rnd = random.Random(i)
    evs = []
    for _ in range(26):
        w = rnd.randint(1, 5)
        evs.append(rnd.choice([
            lambda: n.bill(1, rnd.choice([400, 900, 2500]), wait=w), lambda: n.transfer(1, 700, "A-2", "INTERNAL", wait=w),
            lambda: n.cash(2, 600, wait=w), lambda: n.card(1, 1500, wait=w), lambda: n.salary(2, 50, wait=w)])())
    n.send(*(evs + evs[3:7]), shuffle=True)                        # 30 requests, 4 of them duplicates
    n.send(n.bill(1, 1)); n.send(n.bill(2, 1))
    return n.end()


def messy():
    r1, r2 = ruleset("M1", [FREEZE_BIG, GROUPS[4][1]]), ruleset("M2", [DECLINE_SCAM, GROUPS[2][4], GROUPS[4][1]])
    n = B("messy", r1)
    a, b, c = n.login(1, False), n.login(1, False), n.bill(1, 700)
    n.send(c, b, a)
    n.dup(c)
    n.bad({**c, "amount": 701}, 409, "PAYLOAD_MISMATCH", "same seq, other amount")
    n.dup(c)
    x, u, y, z = n.bill(1, 800), n.update(r2), n.transfer(1, 60000, memo="rent"), n.transfer(1, 5, memo="LOTTERY")
    n.send(z, y, u, x)                                             # rules update inside an out-of-order wave
    n.dup(c); n.dup(u); n.dup(n.start)                             # old answers survive the update
    lost = n.bill(1, 9000)
    n.send(n.bill(1, 10), n.bill(1, 11))                           # one lost event
    n.late(lost); n.late(lost)
    l1, l2 = n.salary(1, 5000), n.login(1, False)
    n.send(n.bill(1, 12))                                          # two lost in a row
    lu = n.update(r1)
    n.send(n.transfer(1, 6, memo="lottery"))                       # a lost RULES_UPDATE: the old rules stay
    n.late(l1); n.late(l2); n.late(lu)
    n.send(n.verdict(lost, "FRAUD")); n.send(n.bill(1, 13))
    return n.end()


def gaps(i):
    """Three lost events in one shuffled wave, with arrived events between them."""
    n = B(f"gaps{i}", ruleset("G", [GROUPS[4][1]]))
    evs, lost = [], []
    for _ in range(3):
        lost.append(n.bill(1, 7000))
        evs += [n.bill(1, 100), n.bill(1, 50)]
    random.Random(i).shuffle(evs)
    n.send(*evs)
    n.late(lost[0]); n.late(lost[2]); n.dup(evs[0])
    n.send(n.bill(1, 60))
    return n.end()


def validation():
    n = B("validation", ruleset("V", [HOLD_MID]))
    GONE = object()
    I, M = "INVALID_FIELD", "MISSING_FIELD"

    def probe(good, label, code, field, value):
        bad = copy.deepcopy(good)
        *pre, last = field.split(".")
        o = bad
        for p in pre:
            o = o[p]
        if value is GONE:
            del o[last]
        else:
            o[last] = value
        n.bad(bad, 400, code, label)

    t = n.transfer(1, 300)
    n.bad("{not json", 400, "MALFORMED_JSON", "broken JSON")
    n.bad("[1,2]", 400, "MALFORMED_JSON", "JSON array")
    n.bad('"hi"', 400, "MALFORMED_JSON", "JSON string")
    for f in ("session_id", "seq", "type", "ts", "received_at", "customer", "account_id", "amount", "rail", "device_id", "geo",
              "counterparty", "customer.id", "customer.home_geo", "counterparty.account_id", "counterparty.bank", "counterparty.first_seen"):
        probe(t, f"{f} absent", M, f, GONE)
    for f in ("amount", "rail", "customer", "ts"):
        probe(t, f"{f} null", M, f, None)
    for f, values in {"amount": ("300", 0, -5, 1.5, True), "rail": ("SWIFT", "npsb", 7), "ts": ("yesterday", "2026-13-40T22:00:00+06:00", 5),
                      "received_at": ("2026-12-10",), "seq": (str(t["seq"]), 0), "customer": ("C-1",), "customer.segment": ("VIP",),
                      "customer.age_band": ("90+",), "counterparty.first_seen": ("last week",), "memo": (5,)}.items():
        for v in values:
            probe(t, f"{f} = {v!r}", I, f, v)
    probe(t, "unknown type", "UNKNOWN_TYPE", "type", "TELEPORT")
    probe(t, "unknown session", "UNKNOWN_SESSION", "session_id", n.sid + "-nope")
    probe(t, "unknown account", "UNKNOWN_ACCOUNT", "account_id", "A-404")
    inner = copy.deepcopy(t)
    inner["rail"] = "INTERNAL"
    probe(inner, "unknown INTERNAL payee", "UNKNOWN_ACCOUNT", "counterparty.account_id", "A-404")
    n.send(t)                                                      # the same seq, now valid
    for make, field, code, value in (
            (lambda: n.login(1), "success", I, "yes"), (lambda: n.card(1, 10), "entry_mode", I, "CHIP"),
            (lambda: n.card(1, 10), "merchant.country", M, GONE), (lambda: n.verdict(t, "FRAUD"), "verdict", I, "MAYBE"),
            (lambda: n.verdict(t, "FRAUD"), "ref_seq", I, "2"), (lambda: n.bill(1, 10), "biller_category", M, GONE),
            (lambda: n.update(ruleset("V2", [HOLD_MID])), "rules", M, GONE), (lambda: n.cash(1, 10), "agent_id", M, GONE),
            (lambda: n.ev("DEVICE_CHANGE", 60, 1, old_device_id="D-1", new_device_id="D-2"), "new_device_id", M, GONE),
            (lambda: n.ev("BENEFICIARY_ADD", 60, 1, beneficiary={"account_id": "X-1", "bank": "B", "name": "N"}), "beneficiary.bank", M, GONE)):
        good = make()
        probe(good, f"{good['type']} {field}", code, field, value)
        n.send(good)
    no_memo = n.transfer(1, 20)
    del no_memo["memo"]                                            # memo may be absent
    no_memo["surprise"] = {"x": 1}                                 # unlisted fields are ignored
    n.send(no_memo)
    n.send(n.bill(1, 21))
    return n.end()


def features(i):
    """Dense random activity: every fact is graded on every payment; the rules swap halfway."""
    g, h = GROUPS[i], GROUPS[(i + 1) % len(GROUPS)]
    n = B(f"features{i}", ruleset(f"F{i}", g), balances=(10 ** 7,) * 3, start="2026-12-10T22:40:00+06:00")
    rnd = random.Random(100 + i)
    first = {(w, p): rnd.choice([None, "2026-11-10", "2026-11-11", "2025-02-28"]) for w in (1, 2, 3) for p in ("X-1", "X-2", "A-2")}
    amt = lambda: rnd.choice([1, 100, 101, 3000, 3333, 5000, 9999, 10000, 12000])
    for k in range(80):
        if k == 40:
            n.send(n.update(ruleset(f"F{i}b", h)))
        w, dev = rnd.choice([1, 1, 2, 3]), rnd.choice(["D-1", "D-1", "D-2"])
        gap = rnd.choice([1, 59, 60, 60, 120, 300, 300, 600])      # lands exactly on window edges often
        memo = rnd.choice([None, "rent", "Lottery WIN", "বিকাশ টাকা", ""])
        x = rnd.random()
        if x < .30:
            p = rnd.choice(["X-1", "X-2"] + ([] if w == 2 else ["A-2"]))
            e = n.transfer(w, amt(), p, "INTERNAL" if p == "A-2" else "RTGS", first[w, p], memo, dev, rnd.choice(["Dhaka", "Rajshahi"]), gap)
        elif x < .42: e = n.cash(w, amt(), rnd.choice(["AG-1", "AG-2"]), memo, wait=gap)
        elif x < .58: e = n.card(w, amt(), rnd.choice([None, "K-1"]), wait=gap)
        elif x < .66: e = n.bill(w, amt(), wait=gap)
        elif x < .82: e = n.login(w, rnd.random() < .4, dev, gap)
        elif x < .86: e = n.ev("SIM_SWAP", gap, w)
        elif x < .89: e = n.ev("DEVICE_CHANGE", gap, w, old_device_id="D-1", new_device_id=dev)
        elif x < .92: e = n.ev("PASSWORD_RESET", gap, w, device_id=dev, method=rnd.choice(["SMS_OTP", "CALL_CENTER"]))
        elif x < .95: e = n.ev("BENEFICIARY_ADD", gap, w, beneficiary={"account_id": rnd.choice(["X-1", "X-2"]), "bank": "B", "name": "N"})
        elif x < .98: e = n.verdict(rnd.randint(2, n.seq), rnd.choice(["FRAUD", "LEGIT"]), gap)
        else: e = n.salary(w, amt(), gap)
        n.send(e)
    return n.end()


def language():
    n = B("language", ruleset("T", TRAPS, disabled=(7,)), balances=(10 ** 7,) * 3)

    def batch():
        for make in (lambda: n.login(1, False), lambda: n.transfer(1, 7000, memo="CASH back"),
                     lambda: n.transfer(2, 12000, rail="RTGS", memo="লটারি জিতেছেন"), lambda: n.transfer(3, 2000, rail="RTGS", memo=""),
                     lambda: n.card(1, 1000), lambda: n.card(2, 999, country="US", cat="Grocery"), lambda: n.card(3, 5000, country="bd", mode="POS"),
                     lambda: n.cash(2, 5000), lambda: n.cash(1, 5001, memo="cash"), lambda: n.bill(2, 10), lambda: n.bill(1, 10, "electricity")):
            n.send(make())
    batch()
    # Ties on priority: code-point order, so "B" before "a" before "b".
    n.send(n.update(ruleset("T2", [GROUPS[6][4], TRAPS[8], TRAPS[11], TRAPS[12]], ids=["b", "a", "B", "c"], prio=[10, 10, 10, 5])))
    batch()
    # Facts are still reported for rules after a stop; the default can be DECLINE.
    n.send(n.update(ruleset("T3", [OK_STOP, HOLD_DORMANT, GROUPS[4][1]], default=("DECLINE", "NONE"))))
    batch()
    n.send(n.update(ruleset("T4", [])))
    n.send(n.bill(1, 10))
    return n.end()


def multi():
    """Several rules match with different outcomes. The strictest wins and gives the reasons (organizers, 10 Dec)."""
    n = B("multi", ruleset("X", [HOLD_DORMANT, DECLINE_CARD, GROUPS[0][2]]))
    for make in (lambda: n.card(2, 50), lambda: n.card(2, 60), lambda: n.card(1, 50), lambda: n.card(1, 60), lambda: n.bill(2, 70)):
        n.send(make())
    return n.end()


def build():
    return [ledger(), capacity(), rush(1), rush(2), messy(), *(gaps(i) for i in range(4)), validation(), language(), multi()] + [features(i) for i in range(len(GROUPS))]
