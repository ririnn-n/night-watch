"""Checks for Night Watch sections 4-7 (facts, features, ledger, pipeline).

Runs in-process (no server needed) for the feature/ledger/pipeline units,
and against a live server for the HTTP-level behaviour.

    python test_sections_4_7.py [base_url]
"""

import json
import sys
import time
import urllib.error
import urllib.request
import uuid

from features import FEATURES, built_in_facts, compute_facts
from ledger import Ledger, dhaka_hour
from pipeline import Pipeline

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8020").rstrip("/")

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


def post(event, timeout=10):
    req = urllib.request.Request(
        BASE + "/decide",
        data=json.dumps(event).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())
    except Exception as e:
        return 0, {"_exc": repr(e)}


# ---------------------------------------------------------------------------
# Event builders
# ---------------------------------------------------------------------------

TS0 = "2026-12-10T22:30:00+06:00"
CUSTOMER = {
    "id": "C-1",
    "segment": "SALARIED",
    "age_band": "26-35",
    "account_age_days": 100,
    "last_active_days": 1,
    "avg_monthly_out": 30000,
    "home_geo": "Dhaka",
}


def ts(offset_min):
    """A ts string offset_min minutes after 2026-12-10T22:30:00+06:00."""
    from datetime import datetime, timedelta, timezone

    base = datetime(2026, 12, 10, 22, 30, 0, tzinfo=timezone(timedelta(hours=6)))
    dt = base + timedelta(minutes=offset_min)
    return dt.strftime("%Y-%m-%dT%H:%M:%S+06:00")


def ev(**kw):
    e = {
        "session_id": kw.pop("session_id", "S"),
        "seq": kw.pop("seq"),
        "ts": kw.pop("ts", ts(0)),
        "received_at": kw.pop("ts", ts(0)),
        "type": kw.pop("type"),
    }
    e.update(kw)
    return e


def login(seq, minute, success=True, customer=None, device="D-1", session="S"):
    return ev(
        session_id=session,
        seq=seq,
        ts=ts(minute),
        type="LOGIN",
        customer=customer or dict(CUSTOMER),
        device_id=device,
        geo="Dhaka",
        success=success,
    )


def transfer(seq, minute, amount=1000, account="A-1", customer=None, rail="NPSB",
             first_seen=None, device="D-1", session="S", cp="X-1"):
    return ev(
        session_id=session,
        seq=seq,
        ts=ts(minute),
        type="TRANSFER",
        customer=customer or dict(CUSTOMER),
        account_id=account,
        amount=amount,
        rail=rail,
        device_id=device,
        geo="Dhaka",
        counterparty={"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen},
    )


def card_txn(seq, minute, amount=1000, card="CARD-1", session="S"):
    return ev(
        session_id=session,
        seq=seq,
        ts=ts(minute),
        type="CARD_TXN",
        customer=dict(CUSTOMER),
        account_id="A-1",
        amount=amount,
        card_id=card,
        merchant={"id": "M-1", "category": "X", "country": "BD"},
        entry_mode="ONLINE",
    )


def mfs_cashout(seq, minute, amount=1000, agent="AG-1", account="A-1", session="S"):
    return ev(
        session_id=session,
        seq=seq,
        ts=ts(minute),
        type="MFS_CASHOUT",
        customer=dict(CUSTOMER),
        account_id=account,
        amount=amount,
        agent_id=agent,
        geo="Dhaka",
    )


def bill_pay(seq, minute, amount=1000, session="S"):
    return ev(
        session_id=session,
        seq=seq,
        ts=ts(minute),
        type="BILL_PAY",
        customer=dict(CUSTOMER),
        account_id="A-1",
        amount=amount,
        biller_category="UTIL",
    )


# ===========================================================================
print("\n== section 7: feature registry covers every f.* name ==")

EXPECTED_FEATURES = {
    "f.agents_90m", "f.bills_20m", "f.card_30m", "f.card_cnt_5m", "f.card_count_10m",
    "f.card_txn_15m", "f.card_max_120m", "f.card_max_30m", "f.cash_count_60m",
    "f.cash_max_45m", "f.cashouts_10m", "f.cp_senders_30m", "f.cust_amt_60m",
    "f.dev_big_60m", "f.dev_fail_30m", "f.dev_people_60m", "f.devices_60m",
    "f.failed_25m", "f.failed_logins_20m", "f.failed_logins_30m",
    "f.failed_logins_45m", "f.failed_logins_60m", "f.last_memo", "f.last_out_memo",
    "f.last_reset_method", "f.mins_since_device_change", "f.mins_since_fail",
    "f.mins_since_login", "f.mins_since_out", "f.mins_since_reset",
    "f.mins_since_sim_swap", "f.new_device", "f.out_cnt_60m", "f.out_count_10m",
    "f.out_count_15m", "f.out_count_20m", "f.out_count_25m", "f.out_count_30m",
    "f.out_new_sum_90m", "f.out_sum_30m_inc", "f.out_sum_15m", "f.out_sum_30m",
    "f.out_sum_60m", "f.out_sum_90m", "f.payers_60m", "f.senders_15m",
    "f.senders_to_cp_60m", "f.small_card_10m", "f.tr_max_60m",
}
missing = EXPECTED_FEATURES - set(FEATURES)
check("all section 7 features registered", not missing, f"missing: {sorted(missing)}")
extra = set(FEATURES) - EXPECTED_FEATURES
check("no unexpected features", not extra, f"extra: {sorted(extra)}")

# ===========================================================================
print("\n== section 7: window semantics (inclusive both ends) ==")

# f.out_count_10m counts OUT events in [t-10, t].
cur = transfer(10, 30)
hist = [transfer(2, 20), transfer(3, 30)]  # t-10 exactly, and t exactly
f = FEATURES["f.out_count_10m"].compute(cur, hist)
check("f.out_count_10m window [t-10, t] inclusive", f == 2, f"got {f}")

hist = [transfer(2, 19)]  # t-11 -> outside
f = FEATURES["f.out_count_10m"].compute(cur, hist)
check("f.out_count_10m excludes t-11", f == 0, f"got {f}")

# f.out_sum_30m_inc: cur COUNTS.
cur = transfer(10, 30, amount=500)
f = FEATURES["f.out_sum_30m_inc"].compute(cur, [])
check("f.out_sum_30m_inc counts the current event", f == 500, f"got {f}")
# f.out_sum_30m: cur no.
f = FEATURES["f.out_sum_30m"].compute(cur, [])
check("f.out_sum_30m excludes the current event", f == 0, f"got {f}")

# ===========================================================================
print("\n== section 7: key matching ==")

cur = transfer(10, 30, account="A-1")
hist = [transfer(2, 25, account="A-2"), transfer(3, 25, account="A-1")]
f = FEATURES["f.out_count_10m"].compute(cur, hist)
check("f.out_count_10m only counts the keyed account", f == 1, f"got {f}")

# Current event without the key -> the feature is MISSING (null).
cur = mfs_cashout(10, 30, account="A-1")
cur_no_key = ev(
    session_id="S", seq=10, ts=ts(30), type="MFS_CASHOUT",
    customer=dict(CUSTOMER), account_id="A-1", amount=1000, agent_id="AG", geo="Dhaka",
)
# A TRANSFER has no card_id, so a card feature has no key -> missing.
cur_card = transfer(10, 30)
hist_card = [card_txn(2, 25)]
f = FEATURES["f.card_30m"].compute(cur_card, hist_card)
check("card feature missing when the current event has no card_id", f is None, f"got {f}")

# ===========================================================================
print("\n== section 7: individual features ==")

# f.agents_90m: DISTINCT agent_id over MFS_CASHOUT [account_id], cur counts.
cur = mfs_cashout(10, 30, agent="AG-3")
hist = [mfs_cashout(2, 25, agent="AG-1"), mfs_cashout(3, 26, agent="AG-1"),
        mfs_cashout(4, 27, agent="AG-2")]
f = FEATURES["f.agents_90m"].compute(cur, hist)
check("f.agents_90m distinct agents incl. current", f == 3, f"got {f}")

# f.card_max_120m counts the current event; f.card_max_30m does not.
cur = card_txn(10, 30, amount=900, card="CARD-1")
hist = [card_txn(2, 20, amount=100, card="CARD-1")]
f = FEATURES["f.card_max_120m"].compute(cur, hist)
check("f.card_max_120m includes the current event", f == 900, f"got {f}")
f = FEATURES["f.card_max_30m"].compute(cur, hist)
check("f.card_max_30m excludes the current event", f == 100, f"got {f}")
f = FEATURES["f.card_max_30m"].compute(cur, [])
check("f.card_max_30m missing when there is none", f is None, f"got {f}")

# f.dev_fail_30m: count LOGIN [device_id] with success==false.
cur = login(10, 30, device="D-1")
hist = [login(2, 25, success=False, device="D-1"), login(3, 25, success=True, device="D-1"),
        login(4, 25, success=False, device="D-2")]
f = FEATURES["f.dev_fail_30m"].compute(cur, hist)
check("f.dev_fail_30m counts failed logins on the same device", f == 1, f"got {f}")

# f.devices_60m: DISTINCT device_id over LOGIN [customer.id].
cur = login(10, 30, device="D-1")
hist = [login(2, 25, device="D-1"), login(3, 26, device="D-2"), login(4, 27, device="D-1")]
f = FEATURES["f.devices_60m"].compute(cur, hist)
check("f.devices_60m distinct devices per customer", f == 2, f"got {f}")

# f.mins_since_sim_swap: floor whole minutes.
cur = ev(session_id="S", seq=10, ts=ts(30), type="SIM_SWAP", customer=dict(CUSTOMER))
hist = [ev(session_id="S", seq=2, ts=ts(15), type="SIM_SWAP", customer=dict(CUSTOMER))]
f = FEATURES["f.mins_since_sim_swap"].compute(cur, hist)
check("f.mins_since_sim_swap floors whole minutes", f == 15, f"got {f}")

# f.failed_logins_45m
cur = login(10, 30)
hist = [login(2, 10, success=False), login(3, 11, success=False)]
f = FEATURES["f.failed_logins_45m"].compute(cur, hist)
check("f.failed_logins_45m counts failed logins", f == 2, f"got {f}")
# The failures are 19 and 20 minutes before t=30, so they are inside the
# 20-minute window too (inclusive both ends).
f = FEATURES["f.failed_logins_20m"].compute(cur, hist)
check("f.failed_logins_20m includes failures at exactly t-20", f == 2, f"got {f}")
# A failure 21 minutes before t=30 falls outside the 20-minute window.
hist2 = [login(2, 9, success=False)]
f = FEATURES["f.failed_logins_20m"].compute(cur, hist2)
check("f.failed_logins_20m excludes failures older than 20 minutes", f == 0, f"got {f}")

# f.last_memo / f.last_out_memo
cur = transfer(10, 30)
memo_ev = transfer(2, 25)
memo_ev["memo"] = "invoice 42"
hist = [memo_ev]
f = FEATURES["f.last_memo"].compute(cur, hist)
check("f.last_memo reads the latest earlier memo", f == "invoice 42", f"got {f}")
# No memo on the latest event -> missing.
hist2 = [transfer(2, 25)]
f = FEATURES["f.last_memo"].compute(cur, hist2)
check("f.last_memo missing when the event has no memo", f is None, f"got {f}")
# f.last_out_memo also sees MFS_CASHOUT; the latest OUT event carries the memo.
hist3 = [mfs_cashout(2, 26), memo_ev]
f = FEATURES["f.last_out_memo"].compute(cur, hist3)
check("f.last_out_memo sees MFS_CASHOUT", f == "invoice 42", f"got {f}")

# f.out_new_sum_90m: SUM over earlier TRANSFER whose counterparty.first_seen is null.
cur = transfer(10, 30)
h1 = transfer(2, 25, amount=100)
h2 = transfer(3, 26, amount=200, first_seen="2026-12-01")
hist = [h1, h2]
f = FEATURES["f.out_new_sum_90m"].compute(cur, hist)
check("f.out_new_sum_90m sums only new-payee transfers", f == 100, f"got {f}")

# f.tr_max_60m: max over earlier TRANSFER, cur no.
cur = transfer(10, 30, amount=9999)
hist = [transfer(2, 25, amount=100)]
f = FEATURES["f.tr_max_60m"].compute(cur, hist)
check("f.tr_max_60m excludes the current event", f == 100, f"got {f}")

# f.small_card_10m: count CARD_TXN [card_id] amount<=100.
cur = card_txn(10, 30, amount=5000, card="CARD-1")
hist = [card_txn(2, 25, amount=50, card="CARD-1"), card_txn(3, 26, amount=500, card="CARD-1")]
f = FEATURES["f.small_card_10m"].compute(cur, hist)
check("f.small_card_10m counts only amounts <= 100", f == 1, f"got {f}")

# f.senders_15m vs f.payers_60m: current-inclusion differs.
cur = transfer(10, 30, cp="X-1")
hist = [transfer(2, 20, account="A-2", cp="X-1")]
f = FEATURES["f.senders_15m"].compute(cur, hist)
check("f.senders_15m counts the current event", f == 2, f"got {f}")
f = FEATURES["f.payers_60m"].compute(cur, hist)
check("f.payers_60m excludes the current event", f == 1, f"got {f}")

# f.cp_senders_30m counts the current event; f.senders_to_cp_60m too.
f = FEATURES["f.cp_senders_30m"].compute(cur, hist)
check("f.cp_senders_30m counts the current event", f == 2, f"got {f}")
f = FEATURES["f.senders_to_cp_60m"].compute(cur, hist)
check("f.senders_to_cp_60m counts the current event", f == 2, f"got {f}")

# f.cust_amt_60m: SUM amount over TRANSFER or LOGIN [customer.id].
cur = transfer(10, 30)
hist = [transfer(2, 25, amount=100)]
f = FEATURES["f.cust_amt_60m"].compute(cur, hist)
check("f.cust_amt_60m sums transfers for the customer", f == 100, f"got {f}")

# f.dev_people_60m: DISTINCT customer.id over LOGIN/TRANSFER [device_id].
cur = transfer(10, 30, device="D-1")
other = dict(CUSTOMER, id="C-2")
hist = [login(2, 25, device="D-1"), login(3, 26, device="D-1", customer=other),
        transfer(4, 27, device="D-1", customer=other)]
f = FEATURES["f.dev_people_60m"].compute(cur, hist)
check("f.dev_people_60m distinct customers per device", f == 2, f"got {f}")

# f.dev_big_60m: count TRANSFER/MFS_CASHOUT [device_id] with amount>=10000.
cur = transfer(10, 30, device="D-1")
hist = [transfer(2, 25, amount=9999, device="D-1"), transfer(3, 26, amount=10000, device="D-1"),
        mfs_cashout(4, 27, amount=50000)]
f = FEATURES["f.dev_big_60m"].compute(cur, hist)
check("f.dev_big_60m counts amounts >= 10000", f == 1, f"got {f}")

# f.bills_20m
cur = bill_pay(10, 30)
hist = [bill_pay(2, 25), bill_pay(3, 26)]
f = FEATURES["f.bills_20m"].compute(cur, hist)
check("f.bills_20m counts bill payments", f == 2, f"got {f}")

# f.cash_count_60m [customer.id] vs f.cashouts_10m [account_id]
cur = mfs_cashout(10, 30)
hist = [mfs_cashout(2, 25)]
f = FEATURES["f.cash_count_60m"].compute(cur, hist)
check("f.cash_count_60m keys on the customer", f == 1, f"got {f}")
f = FEATURES["f.cashouts_10m"].compute(cur, hist)
check("f.cashouts_10m keys on the account", f == 1, f"got {f}")

# f.mins_since_out
cur = transfer(10, 30)
hist = [bill_pay(2, 20)]
f = FEATURES["f.mins_since_out"].compute(cur, hist)
check("f.mins_since_out floors whole minutes", f == 10, f"got {f}")

# f.new_device / f.mins_since_device_change
cur = login(10, 30)
dc = ev(session_id="S", seq=2, ts=ts(25), type="DEVICE_CHANGE", customer=dict(CUSTOMER),
        old_device_id="D-0", new_device_id="D-9")
f = FEATURES["f.new_device"].compute(cur, [dc])
check("f.new_device reads the latest new_device_id", f == "D-9", f"got {f}")
f = FEATURES["f.mins_since_device_change"].compute(cur, [dc])
check("f.mins_since_device_change is 5", f == 5, f"got {f}")

# f.last_reset_method / f.mins_since_reset
pr = ev(session_id="S", seq=2, ts=ts(25), type="PASSWORD_RESET", customer=dict(CUSTOMER),
        device_id="D-1", method="OTP")
f = FEATURES["f.last_reset_method"].compute(cur, [pr])
check("f.last_reset_method reads the method", f == "OTP", f"got {f}")
f = FEATURES["f.mins_since_reset"].compute(cur, [pr])
check("f.mins_since_reset is 5", f == 5, f"got {f}")

# ===========================================================================
print("\n== section 6: built-in facts ==")

cur = transfer(10, 30, amount=15000, first_seen=None)
facts = built_in_facts(cur, available_balance=80000)
check("account.balance is the available balance", facts["account.balance"] == 80000, facts)
check("txn.hour is the Dhaka hour", facts["txn.hour"] == 23, facts)
check("txn.geo_is_home compares geo to home_geo", facts["txn.geo_is_home"] is True, facts)
check(
    "txn.amount_pct_of_monthly_avg = floor(amount*100/max(1,avg))",
    facts["txn.amount_pct_of_monthly_avg"] == 50,
    facts,
)
check("counterparty.is_new when first_seen is null", facts["counterparty.is_new"] is True, facts)
check("counterparty.first_seen_days missing when first_seen is null",
      facts["counterparty.first_seen_days"] is None, facts)

cur2 = transfer(10, 30, amount=15000, first_seen="2026-12-05")
facts2 = built_in_facts(cur2, available_balance=80000)
check("counterparty.is_new false when first_seen is set", facts2["counterparty.is_new"] is False, facts2)
check(
    "counterparty.first_seen_days counts Dhaka calendar days",
    facts2["counterparty.first_seen_days"] == 5,
    facts2,
)

# event.* paths
facts3 = compute_facts(cur2, [], ["event.amount", "event.rail", "event.customer.segment",
                                   "event.memo", "event.counterparty.first_seen",
                                   "event.nonexistent"], 80000)
check("event.amount reads the event", facts3["event.amount"] == 15000, facts3)
check("event.customer.segment reads nested", facts3["event.customer.segment"] == "SALARIED", facts3)
check("event.memo absent -> null", facts3["event.memo"] is None, facts3)
check("unknown fact name -> null", facts3["event.nonexistent"] is None, facts3)

# ===========================================================================
print("\n== section 5: ledger ==")

accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
            "A-2": {"account_id": "A-2", "customer_id": "C-2", "balance": 5000}}
led = Ledger(accounts, hold_capacity_per_hour=2)
check("available balance equals the balance", led.available_balance("A-1") == 10000, led.available_balance("A-1"))

led.open_hold(seq=5, account_id="A-1", amount=3000, event=transfer(5, 30), ts=ts(30))
check("a HOLD lowers the available balance", led.available_balance("A-1") == 7000, led.available_balance("A-1"))
check("a HOLD debits the sender", led.balance_of("A-1") == 7000, led.balance_of("A-1"))
check("hold capacity counts the final hold", led.hold_capacity_count(ts(30)) == 1, led.hold_capacity_used)

led.release_hold(led.holds[5])
check("FRAUD gives the money back", led.available_balance("A-1") == 10000, led.available_balance("A-1"))
check("FRAUD restores the balance", led.balance_of("A-1") == 10000, led.balance_of("A-1"))
check("hold capacity is never refunded in that hour", led.hold_capacity_count(ts(30)) == 1, led.hold_capacity_used)

# The hold bucket is per Dhaka hour.
led2 = Ledger(accounts, hold_capacity_per_hour=1)
led2.open_hold(seq=1, account_id="A-1", amount=100, event=transfer(1, 10), ts=ts(10))
check("a different hour has its own capacity", led2.hold_capacity_available(ts(70)), led2.hold_capacity_used)
check("the same hour is exhausted", not led2.hold_capacity_available(ts(10)), led2.hold_capacity_used)

# dhaka_hour bucket key
check("dhaka_hour key", dhaka_hour("2026-12-10T23:05:00+06:00") == "2026-12-10T23", dhaka_hour("2026-12-10T23:05:00+06:00"))

# ===========================================================================
print("\n== section 5: pipeline steps 1-7 ==")

# Step 1: money-in credits even when the account is frozen.
accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 0}}
led = Ledger(accounts, 5)
led.freeze("A-1")
pipe = Pipeline(led)
salary = ev(session_id="S", seq=2, ts=ts(10), type="SALARY_CREDIT", customer=dict(CUSTOMER),
            account_id="A-1", amount=5000, source="ACME")
body = pipe.process_money_event(salary, [], None)
check("money-in is APPROVE", body["decision"] == "APPROVE", body)
check("money-in reasons are [NONE]", body["reason_codes"] == ["NONE"], body)
check("money-in credits even when frozen", body["balance_after"] == 5000, body)
check("money-in has no matched rules", body["matched_rules"] == [], body)

# Step 2: frozen account -> DECLINE ACCOUNT_FROZEN.
accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 100000}}
led = Ledger(accounts, 5)
led.freeze("A-1")
pipe = Pipeline(led)
tr = transfer(2, 10, amount=1000)
body = pipe.process_money_event(tr, [], None)
check("frozen account -> DECLINE", body["decision"] == "DECLINE", body)
check("frozen reason code", body["reason_codes"] == ["ACCOUNT_FROZEN"], body)
check("frozen -> no actions", body["actions"] == [], body)
check("frozen -> no money moves", body["balance_after"] == 100000, body)

# Step 3: insufficient funds.
accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 100}}
led = Ledger(accounts, 5)
pipe = Pipeline(led)
tr = transfer(2, 10, amount=500)
body = pipe.process_money_event(tr, [], None)
check("insufficient -> DECLINE", body["decision"] == "DECLINE", body)
check("insufficient reason code", body["reason_codes"] == ["INSUFFICIENT_FUNDS"], body)
check("insufficient -> balance unchanged", body["balance_after"] == 100, body)

# Step 7: APPROVE debits.
accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 10000}}
led = Ledger(accounts, 5)
pipe = Pipeline(led)
tr = transfer(2, 10, amount=2500)
body = pipe.process_money_event(tr, [], None)
check("default ruleset APPROVE", body["decision"] == "APPROVE", body)
check("APPROVE debits the amount", body["balance_after"] == 7500, body)

# Approved INTERNAL transfer credits the receiver immediately.
accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
            "A-2": {"account_id": "A-2", "customer_id": "C-2", "balance": 0}}
led = Ledger(accounts, 5)
pipe = Pipeline(led)
tr = transfer(2, 10, amount=2500, rail="INTERNAL", cp="A-2")
body = pipe.process_money_event(tr, [], None)
check("approved INTERNAL credits the receiver", led.balance_of("A-2") == 2500, led.balance_of("A-2"))
check("approved INTERNAL debits the sender", body["balance_after"] == 7500, body)

# Step 5: HOLD capacity exceeded -> APPROVE with HOLD_CAPACITY_EXCEEDED.
accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 100000}}
led = Ledger(accounts, 1)
pipe = Pipeline(led)
led.consume_hold_capacity(ts(10))
from pipeline import evaluate_rules  # noqa: E402

orig = evaluate_rules
import pipeline as pipeline_mod  # noqa: E402

pipeline_mod.evaluate_rules = lambda rules, cur, hist, ledger: pipeline_mod.RuleResult(
    decision="HOLD", reason_codes=["ACCOUNT_TAKEOVER"], matched_rules=["R-X"], freeze=False
)
tr = transfer(2, 10, amount=1000)
body = pipe.process_money_event(tr, [], None)
check("hold capacity exceeded -> APPROVE", body["decision"] == "APPROVE", body)
check("hold capacity reason code", body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"], body)
check("hold capacity keeps matched_rules", body["matched_rules"] == ["R-X"], body)

# A HOLD reserves the money.
accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 100000}}
led = Ledger(accounts, 5)
pipe = Pipeline(led)
tr = transfer(2, 10, amount=1000)
body = pipe.process_money_event(tr, [], None)
check("HOLD debits the sender", body["balance_after"] == 99000, body)

pipeline_mod.evaluate_rules = orig

# ===========================================================================
print("\n== section 5: analyst verdicts ==")

accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
            "A-2": {"account_id": "A-2", "customer_id": "C-2", "balance": 0}}
led = Ledger(accounts, 5)
pipe = Pipeline(led)
pipeline_mod.evaluate_rules = lambda rules, cur, hist, ledger: pipeline_mod.RuleResult(
    decision="HOLD", reason_codes=["ACCOUNT_TAKEOVER"], matched_rules=["R-X"], freeze=False
)
tr = transfer(2, 10, amount=4000, rail="INTERNAL", cp="A-2")
body = pipe.process_money_event(tr, [], None)
check("held INTERNAL does not credit the receiver yet", led.balance_of("A-2") == 0, led.balance_of("A-2"))

# LEGIT captures and credits the receiver.
verdict = ev(session_id="S", seq=3, ts=ts(20), type="ANALYST_VERDICT", ref_seq=2, verdict="LEGIT")
effect = pipe.apply_verdict(verdict)
check("LEGIT captures the hold", effect and effect["action"] == "captured", effect)
check("LEGIT credits the INTERNAL receiver", led.balance_of("A-2") == 4000, led.balance_of("A-2"))
check("LEGIT keeps the money out of the sender", led.available_balance("A-1") == 96000, led.available_balance("A-1"))
check("LEGIT settles the sender's balance", led.balance_of("A-1") == 96000, led.balance_of("A-1"))

# A repeat verdict changes nothing.
effect2 = pipe.apply_verdict(verdict)
check("a repeat verdict changes nothing", effect2 is None, effect2)
check("a repeat verdict does not credit twice", led.balance_of("A-2") == 4000, led.balance_of("A-2"))

# FRAUD releases the reservation and marks the counterparty as fraud.
accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 100000}}
led = Ledger(accounts, 5)
pipe = Pipeline(led)
pipeline_mod.evaluate_rules = lambda rules, cur, hist, ledger: pipeline_mod.RuleResult(
    decision="HOLD", reason_codes=["MULE_ACTIVITY"], matched_rules=["R-Y"], freeze=False
)
tr = transfer(2, 10, amount=4000, cp="X-77")
pipe.process_money_event(tr, [], None)
check("held money leaves the available balance", led.available_balance("A-1") == 96000, led.available_balance("A-1"))
check("held money left the balance", led.balance_of("A-1") == 96000, led.balance_of("A-1"))
verdict = ev(session_id="S", seq=3, ts=ts(20), type="ANALYST_VERDICT", ref_seq=2, verdict="FRAUD")
effect = pipe.apply_verdict(verdict)
check("FRAUD releases the hold", effect and effect["action"] == "released", effect)
check("FRAUD returns the money to the sender", led.available_balance("A-1") == 100000, led.available_balance("A-1"))
check("FRAUD marks the counterparty as confirmed fraud", led.is_confirmed_fraud("X-77"), led.confirmed_fraud)

# A verdict for a seq that is not an open hold has no effect.
v = ev(session_id="S", seq=4, ts=ts(30), type="ANALYST_VERDICT", ref_seq=99, verdict="FRAUD")
check("verdict for an unknown seq has no effect", pipe.apply_verdict(v) is None, "")

pipeline_mod.evaluate_rules = orig

# ===========================================================================
print("\n== HTTP: money events through the service ==")

session = "H-" + uuid.uuid4().hex[:8]
start = {
    "session_id": session, "seq": 1, "ts": TS0, "received_at": TS0, "type": "SESSION_START",
    "config": {
        "night_start": TS0, "night_end": ts(330), "hold_capacity_per_hour": 5,
        "gap_timeout_ms": 1500,
        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
        "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
    },
}
st, body = post(start)
check("SESSION_START ok", st == 200 and body.get("decision") == "ACK", f"{st} {body}")

tr = transfer(2, 10, amount=5000, session=session)
st, body = post(tr)
check("money event over HTTP -> 200", st == 200, f"{st} {body}")
check("money event decision", body.get("decision") == "APPROVE", body)
check("money event has balance_after", body.get("balance_after") == 95000, body)
check("money event has facts", isinstance(body.get("facts"), dict), body)
check("money event has an explanation", isinstance(body.get("explanation"), str), body)

# A non-money event still ACKs.
st, body = post(login(3, 20, session=session))
check("non-money event still ACKs", st == 200 and body.get("decision") == "ACK", f"{st} {body}")

# Insufficient funds over HTTP.
tr = transfer(4, 30, amount=999999, session=session)
st, body = post(tr)
check("insufficient funds over HTTP", st == 200 and body.get("reason_codes") == ["INSUFFICIENT_FUNDS"], f"{st} {body}")

# ===========================================================================
print("\n== section 9: Night 0 sanity facts ==")

# The spec states the exact fact values for Night 0's seq 6 transfer.
night = json.load(open("Night_Watch_Night_0.json", encoding="utf-8"))
by_seq = {x["event"]["seq"]: x["event"] for x in night["deliveries"]}
night_history = [by_seq[2], by_seq[3], by_seq[4]]  # LOGIN, LOGIN, SIM_SWAP
night_facts = compute_facts(
    by_seq[6],
    night_history,
    [
        "f.mins_since_sim_swap",
        "counterparty.is_new",
        "f.out_count_10m",
        "f.failed_logins_45m",
    ],
    65000,
)
expected_night_facts = {
    "f.mins_since_sim_swap": 15,
    "counterparty.is_new": True,
    "f.out_count_10m": 0,
    "f.failed_logins_45m": 2,
}
check("Night 0 facts match section 9", night_facts == expected_night_facts, f"{night_facts}")

# ===========================================================================
print("\n== section 4: facts in the response ==")

# With the stub ruleset no rule reads a fact, so the response carries no
# facts beyond the empty set.
session2 = "F-" + uuid.uuid4().hex[:8]
start2 = {
    "session_id": session2, "seq": 1, "ts": TS0, "received_at": TS0, "type": "SESSION_START",
    "config": {
        "night_start": TS0, "night_end": ts(330), "hold_capacity_per_hour": 5,
        "gap_timeout_ms": 1500,
        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
        "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
    },
}
st, body = post(start2)
check("SESSION_START (facts session) ok", st == 200, f"{st} {body}")

# A LOGIN first so a feature has history to read.
st, body = post(login(2, 10, session=session2))
check("LOGIN ok", st == 200, f"{st} {body}")

# A money event: facts are present but empty because the stub reads none.
tr = transfer(3, 20, amount=5000, session=session2)
st, body = post(tr)
check("money response has a facts dict", isinstance(body.get("facts"), dict), body)
check("stub rules read no facts -> empty facts", body.get("facts") == {}, body)

# A money event that reaches step 2 (frozen) or step 3 (insufficient) also
# carries an empty facts dict, never null.
tr = transfer(4, 30, amount=999999, session=session2)
st, body = post(tr)
check("insufficient funds carries a facts dict", isinstance(body.get("facts"), dict), body)

# ===========================================================================
print("\n== section 4: the fact path is wired into the pipeline ==")

# With the stub ruleset nothing is read, so the facts stay empty.  Stub the
# reader to prove the facts flow through to the response.
from pipeline import Pipeline as _Pipeline  # noqa: E402
import pipeline as pipeline_mod  # noqa: E402

accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 100000}}
led = Ledger(accounts, 5)
pipe = Pipeline(led)


def rules_reading(*names):
    """A live ruleset whose single rule reads the given facts."""
    return {
        "compiled": [
            {
                "id": "R-1", "priority": 10, "text": "t",
                "when": {"all": [{"fact": n, "op": "eq", "value": 1} for n in names]},
                "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
                "stop": False,
            }
        ],
        "default": {"decision": "APPROVE", "reason": "NONE"},
    }


tr = transfer(2, 30, amount=5000, first_seen=None)
body = pipe.process_money_event(
    tr, [], rules_reading("f.out_count_10m", "counterparty.is_new")
)
check(
    "facts reach the response when a rule reads them",
    body.get("facts") == {"f.out_count_10m": 0, "counterparty.is_new": True},
    body.get("facts"),
)
check("the fact values are right", body.get("facts", {}).get("counterparty.is_new") is True, body)

# account.balance is the available balance just before the event.
body = pipe.process_money_event(
    transfer(3, 40, amount=5000), [], rules_reading("account.balance", "txn.hour")
)
check(
    "account.balance is the balance before the event",
    body.get("facts", {}).get("account.balance") == 95000,
    body.get("facts"),
)
check("txn.hour is reported", body.get("facts", {}).get("txn.hour") == 23, body.get("facts"))
# ===========================================================================
print("\n== section 5 step 6: freeze on a declining rule ==")

accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 100000}}
led = Ledger(accounts, 5)
pipe = Pipeline(led)
pipeline_mod.evaluate_rules = lambda rules, cur, hist, ledger: pipeline_mod.RuleResult(
    decision="DECLINE",
    reason_codes=["ACCOUNT_TAKEOVER"],
    matched_rules=["R-ATO-02"],
    freeze=True,
)
tr = transfer(2, 10, amount=60000)
body = pipe.process_money_event(tr, [], {"default": {"decision": "APPROVE", "reason": "NONE"}})
check("a freezing rule -> DECLINE", body["decision"] == "DECLINE", body)
check("a freezing rule -> FREEZE action",
      body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}], body["actions"])
check("the account is frozen forever", led.is_frozen("A-1"), led.frozen)
check("a decline moves no money", body["balance_after"] == 100000, body)

# The next event on the frozen account is declined with ACCOUNT_FROZEN.
tr2 = transfer(3, 20, amount=1000)
body2 = pipe.process_money_event(tr2, [], {"default": {"decision": "APPROVE", "reason": "NONE"}})
check("a frozen account -> ACCOUNT_FROZEN", body2["reason_codes"] == ["ACCOUNT_FROZEN"], body2)
check("a frozen account -> no actions", body2["actions"] == [], body2)

# A declining rule without freeze produces no action.
accounts = {"A-1": {"account_id": "A-1", "customer_id": "C-1", "balance": 100000}}
led = Ledger(accounts, 5)
pipe = Pipeline(led)
pipeline_mod.evaluate_rules = lambda rules, cur, hist, ledger: pipeline_mod.RuleResult(
    decision="DECLINE", reason_codes=["MULE_ACTIVITY"], matched_rules=["R-MULE"], freeze=False
)
body = pipe.process_money_event(
    transfer(2, 10, amount=1000), [], {"default": {"decision": "APPROVE", "reason": "NONE"}}
)
check("a decline without freeze -> no action", body["actions"] == [], body["actions"])
check("a decline without freeze -> not frozen", not led.is_frozen("A-1"), led.frozen)

pipeline_mod.evaluate_rules = orig

# ===========================================================================
print("\n== summary ==")
print(f"{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
for f in FAILURES:
    print("  FAIL:", f)
sys.exit(1 if FAILURES else 0)
