"""Spoken rules and their exact meaning, translated by hand from Rule Language sections 1.7 and 2."""
EXACT = {}   # text -> {"when","then","stop"}
ATO, MULE, SCAM, TEST, DORM = ("ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
                               "CARD_TESTING", "DORMANT_REACTIVATION")


def L(f, op, v=None): return {"fact": f, "op": op} if op == "is_missing" else {"fact": f, "op": op, "value": v}
def All(*c): return {"all": list(c)}
def Any(*c): return {"any": list(c)}
def Not(c): return {"not": c}


def R(text, when, decision="APPROVE", reason="NONE", freeze=False, stop=False):
    EXACT[text] = {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}
    return text


def ruleset(version, texts, default=("APPROVE", "NONE"), disabled=(), prio=None, ids=None):
    return {"version": version, "default": {"decision": default[0], "reason": default[1]}, "rules": [
        {"id": ids[i] if ids else f"R-{version}-{i+1:02d}", "priority": prio[i] if prio else (i + 1) * 10,
         "enabled": i not in disabled, "text": t} for i, t in enumerate(texts)]}


def rules_of(rs): return {r["id"]: EXACT[r["text"]] for r in rs["rules"]}


OK = "approve it with no fraud reason and keep checking the rest."
OUT = "outgoing payments (transfers, MFS cash-outs, card payments or bill payments)"


def ok(cond, when): return R(f"If {cond}, {OK}", when)


# Every feature and built-in fact, in groups. All APPROVE/NONE, so facts are graded on every payment.
GROUPS = [
    [ok("the same account has paid 2 or more bills in the 20 minutes before this event, not counting this one", L("f.bills_20m", "gte", 2)),
     ok("the cash-outs from this account in the 90 minutes before this event, counting this one, went through at least 2 different MFS agents", L("f.agents_90m", "gte", 2)),
     R("Approve it with no fraud reason and keep checking the rest if the same card was already used for 2 or more card payments in the 30 minutes before this one.", L("f.card_30m", "gte", 2)),
     ok("the same card made more than 1 card payment in the 5 minutes before this one", L("f.card_cnt_5m", "gt", 1)),
     ok("the number of earlier card payments with this card in the 10 minutes before this event is at least 2", L("f.card_count_10m", "gte", 2)),
     ok("the largest card payment made with this card in the 120 minutes before this event, counting the current one too, is 10000 Taka or more", L("f.card_max_120m", "gte", 10000)),
     ok("the largest earlier payment with the same card in the 30 minutes before this one, not counting this one, is 100 Taka or less", L("f.card_max_30m", "lte", 100)),
     ok("this card has 3 or more earlier card payments in the 15 minutes before this event", L("f.card_txn_15m", "gte", 3))],
    [ok("this customer made at least 2 MFS cash-outs in the 60 minutes before this event", L("f.cash_count_60m", "gte", 2)),
     ok("the biggest earlier MFS cash-out from the same account in the 45 minutes before this event was more than 5000 Taka", L("f.cash_max_45m", "gt", 5000)),
     ok("there was at least 1 earlier MFS cash-out from this account in the 10 minutes before this event", L("f.cashouts_10m", "gte", 1)),
     ok("transfers to the same payee account in the 30 minutes before this event, counting this transfer as well, came from 2 or more different accounts", L("f.cp_senders_30m", "gte", 2)),
     ok("the total amount of this customer's earlier transfers or logins in the 60 minutes before this event is 20000 Taka or more", L("f.cust_amt_60m", "gte", 20000)),
     ok("the same device was used for 2 or more earlier transfers or MFS cash-outs of at least 10000 Taka each in the 60 minutes before this event", L("f.dev_big_60m", "gte", 2)),
     ok("there were 2 or more failed logins on the same device in the 30 minutes before this event", L("f.dev_fail_30m", "gte", 2)),
     ok("at least 2 different customers logged in or sent transfers on this same device in the 60 minutes before this event, not counting this event", L("f.dev_people_60m", "gte", 2))],
    [ok("this customer's logins in the 60 minutes before this event came from more than 1 different device", L("f.devices_60m", "gt", 1)),
     ok("the customer failed to log in 2 or more times in the 25 minutes before this event", L("f.failed_25m", "gte", 2)),
     ok("the customer failed to log in at least 2 times in the 20 minutes before this event", L("f.failed_logins_20m", "gte", 2)),
     ok("the number of failed logins by this customer in the 30 minutes before this event is more than 2", L("f.failed_logins_30m", "gt", 2)),
     ok("this customer has 1 or more failed logins in the 45 minutes before this event", L("f.failed_logins_45m", "gte", 1)),
     ok("this customer has no more than 1 failed login in the 60 minutes before this event", L("f.failed_logins_60m", "lte", 1)),
     ok('the memo of the latest earlier transfer from this account contains any of these, ignoring case: "LOTTERY", "বিকাশ"', L("f.last_memo", "contains_any", ["LOTTERY", "বিকাশ"])),
     ok("the memo on the latest earlier transfer or MFS cash-out from the same account is missing or null", L("f.last_out_memo", "is_missing"))],
    [ok('the method of the customer\'s latest password reset is equal to "CALL_CENTER"', L("f.last_reset_method", "eq", "CALL_CENTER")),
     ok("the customer's latest device change was 30 minutes ago or less", L("f.mins_since_device_change", "lte", 30)),
     ok("the customer's latest failed login was less than 10 minutes ago", L("f.mins_since_fail", "lt", 10)),
     ok("the customer's latest successful login was more than 15 minutes ago", L("f.mins_since_login", "gt", 15)),
     ok("the latest earlier outgoing payment (a transfer, MFS cash-out, card payment or bill payment) from this account was 5 minutes ago or less", L("f.mins_since_out", "lte", 5)),
     ok("the customer's password was last reset 45 minutes ago or less", L("f.mins_since_reset", "lte", 45)),
     ok("the customer's latest SIM swap was at least 20 minutes ago", L("f.mins_since_sim_swap", "gte", 20)),
     ok('the new device from the customer\'s latest device change is one of these: "D-2"', L("f.new_device", "in", ["D-2"]))],
    [ok(f"this account made 4 or more earlier {OUT} in the 60 minutes before this event", L("f.out_cnt_60m", "gte", 4)),
     ok(f"the number of {OUT} from the same account in the 10 minutes before this one is at least 1", L("f.out_count_10m", "gte", 1)),
     ok(f"the number of {OUT} from the same account in the 15 minutes before this one is at least 2", L("f.out_count_15m", "gte", 2)),
     ok(f"the number of {OUT} from the same account in the 20 minutes before this one is more than 2", L("f.out_count_20m", "gt", 2)),
     ok(f"the account has already sent 3 or more {OUT} in the 25 minutes before this one", L("f.out_count_25m", "gte", 3)),
     ok(f"the account has already sent less than 2 {OUT} in the 30 minutes before this one", L("f.out_count_30m", "lt", 2)),
     ok("this account's earlier transfers to payees the customer had never paid before add up to 10000 Taka or more in the 90 minutes before this event", L("f.out_new_sum_90m", "gte", 10000)),
     ok(f"the total of this account's {OUT} in the 30 minutes before this event, counting the current one as well, is 20000 Taka or more", L("f.out_sum_30m_inc", "gte", 20000))],
    [ok(f"the total of this account's earlier {OUT} in the 15 minutes before this event, not counting this one, is more than 5000 Taka", L("f.out_sum_15m", "gt", 5000)),
     ok(f"the total of this account's earlier {OUT} in the 30 minutes before this event, not counting this one, is at least 20000 Taka", L("f.out_sum_30m", "gte", 20000)),
     ok(f"the total of this account's earlier {OUT} in the 60 minutes before this event, not counting this one, is at least 30000 Taka", L("f.out_sum_60m", "gte", 30000)),
     ok(f"the total of this account's earlier {OUT} in the 90 minutes before this event, not counting this one, is at least 40000 Taka", L("f.out_sum_90m", "gte", 40000)),
     ok("1 or more different accounts sent an earlier transfer to the same payee account in the 60 minutes before this event, not counting this one", L("f.payers_60m", "gte", 1)),
     ok("transfers to the same payee account in the 15 minutes before this event, counting this one, came from at least 2 different accounts", L("f.senders_15m", "gte", 2)),
     ok("transfers to the same payee account in the 60 minutes before this event, counting this one, came from at least 2 different accounts", L("f.senders_to_cp_60m", "gte", 2)),
     ok("the same card had 2 or more earlier card payments of no more than 100 Taka each in the 10 minutes before this event", L("f.small_card_10m", "gte", 2)),
     ok("the largest earlier transfer from this account in the 60 minutes before this event was 10000 Taka or more", L("f.tr_max_60m", "gte", 10000))],
    [ok("what the customer could still spend from the account just before this event is less than 9950000 Taka", L("account.balance", "lt", 9950000)),
     ok("the hour a clock in Dhaka showed when the event happened is less than 5", L("txn.hour", "lt", 5)),
     ok("whether this payment was made in the customer's home district is equal to false", L("txn.geo_is_home", "eq", False)),
     ok("the amount as a percentage of the customer's average monthly outgoing amount is 33 or more", L("txn.amount_pct_of_monthly_avg", "gte", 33)),
     ok("it's a transfer to a payee this customer has never paid before", L("counterparty.is_new", "eq", True)),
     ok("the customer first paid this payee 30 days ago or less, counted on a calendar in Dhaka", L("counterparty.first_seen_days", "lte", 30)),
     ok("the bank's analysts have confirmed the payee of this transfer as a fraudster", L("counterparty.confirmed_fraud", "eq", True)),
     ok("the customer last added this payee as a beneficiary 30 minutes ago or less", L("counterparty.mins_since_beneficiary_add", "lte", 30))],
]

# Conventions and traps.
TRAPS = [
    ok("the customer failed to log in 1 or more times in the 15 minutes before this event", L("f.failed_logins_15m", "gte", 1)),   # no such window
    ok("it is not the case that the customer's risk score is less than 70", Not(L("undefined.risk_score", "lt", 70))),
    ok("whether the payee is new equals the number 1", L("counterparty.is_new", "eq", 1)),
    ok('the amount is equal to the string "7000"', L("event.amount", "eq", "7000")),
    ok('the merchant\'s country is none of these: "BD"', L("event.merchant.country", "not_in", ["BD"])),
    ok('it is not the case that the merchant\'s country is one of these: "BD"', Not(L("event.merchant.country", "in", ["BD"]))),
    ok('the merchant\'s category is something other than "GROCERY"', L("event.merchant.category", "neq", "GROCERY")),
    ok("the transfer's rail is one of an empty list of values, which is never true", L("event.rail", "in", [])),
    ok("all of an empty list of conditions are met, which is always true", All()),
    ok("any one of an empty list of conditions is met, which is never true", Any()),
    ok('the memo on this event contains any of these, ignoring case: "Cash", "লটারি"', L("event.memo", "contains_any", ["Cash", "লটারি"])),
    ok("the memo on this event is missing or null", L("event.memo", "is_missing")),
    ok("both the customer is aged 60 or more and the amount is more than 5000 Taka", All(L("event.customer.age_band", "eq", "60+"), L("event.amount", "gt", 5000))),
    R("Approve it with no fraud reason, and keep checking the rest, when both of these are true: either the transfer was sent by RTGS or it's a card payment made online, and it is not the case that either the amount is less than 1000 Taka or the customer is a student.",
      All(Any(L("event.rail", "eq", "RTGS"), L("event.entry_mode", "eq", "ONLINE")), Not(Any(L("event.amount", "lt", 1000), L("event.customer.segment", "eq", "STUDENT"))))),
    ok("three things are true: the customer was last active at least 365 days before tonight, the customer's account was opened more than 700 days ago, and any one of these: it's an MFS cash-out, it's a bill payment, or the amount is at least 10000 Taka",
       All(L("event.customer.last_active_days", "gte", 365), L("event.customer.account_age_days", "gt", 700), Any(L("event.type", "eq", "MFS_CASHOUT"), L("event.type", "eq", "BILL_PAY"), L("event.amount", "gte", 10000)))),
    ok('the bill is of the kind "ELECTRICITY"', L("event.biller_category", "eq", "ELECTRICITY")),
]

# Simple rules that drive decisions.
HOLD_MID = R("Hold it for the analysts as mule activity when the amount is 1000 Taka or more, and don't check any further rules.", L("event.amount", "gte", 1000), "HOLD", MULE, stop=True)
FREEZE_BIG = R("If the amount is at least 50000 Taka, decline it as an account takeover, freeze the account, and don't check any further rules.", L("event.amount", "gte", 50000), "DECLINE", ATO, True, True)
DECLINE_SCAM = R('If the memo on this event contains any of these, ignoring case: "lottery", decline it as a social engineering scam and don\'t check any further rules.', L("event.memo", "contains_any", ["lottery"]), "DECLINE", SCAM, stop=True)
DECLINE_FRAUDSTER = R("Decline it as mule activity if the bank's analysts have confirmed this payee as a fraudster, and don't check any further rules.", L("counterparty.confirmed_fraud", "eq", True), "DECLINE", MULE, stop=True)
HOLD_DORMANT = R("If the customer was last active 180 days or more before tonight, hold it as a dormant reactivation, and keep checking the rest.", L("event.customer.last_active_days", "gte", 180), "HOLD", DORM)
DECLINE_CARD = R("If the same card had 1 or more earlier card payments of no more than 100 Taka each in the 10 minutes before this event, decline it as card testing, and keep checking the rest.", L("f.small_card_10m", "gte", 1), "DECLINE", TEST)
OK_STOP = R("If the amount is less than 500 Taka, approve it with no fraud reason and don't check any further rules.", L("event.amount", "lt", 500), stop=True)


def register_night0(night):
    """Night 0, exact rules as printed in Rule Language 1.7."""
    sim, new = L("f.mins_since_sim_swap", "lte", 60), L("counterparty.is_new", "eq", True)
    either = Any(L("event.amount", "gte", 50000), L("f.out_count_10m", "gte", 1))
    for d in night["deliveries"]:
        e = d["event"]
        for r in (e.get("rules") or e.get("config", {}).get("rules") or {"rules": []})["rules"]:
            if r["id"] == "R-ATO-02":
                R(r["text"], All(sim, new, either), "DECLINE", ATO, True, True)
            else:
                R(r["text"], All(L("f.failed_logins_45m", "gte", 2), sim), "HOLD", ATO)
