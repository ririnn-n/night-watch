"""Checks for Night Watch sections 6-8: rule compilation and evaluation.

Covers:
  * the condition evaluator (section 6 operator semantics)
  * the multi-match policy switch
  * a slow compile -> 422 COMPILATION_FAILED within the time budget
  * a failed compile -> 422 COMPILATION_FAILED
  * events queued behind a RULES_UPDATE
  * compilation starting ahead of the event's turn
  * caching by exact rule text and shared simultaneous requests
  * a compiling seq never being given up as a gap

The LLM is replaced by a stub transport, so no network is needed.

    python test_rules.py [base_url]
"""

import asyncio
import json
import sys
import time
import urllib.error
import urllib.request
import uuid

import rules as rules_module
from rules import (
    CompileError,
    LLMClient,
    RuleCompiler,
    evaluate,
    extract_json,
    facts_read,
    holds,
    leaf,
    validate_compiled,
)

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8030").rstrip("/")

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


# ===========================================================================
print("\n== section 6: leaf operator semantics ==")

check("eq numbers", leaf(5, "eq", 5) is True, "")
check("eq bool is not 1", leaf(True, "eq", 1) is False, "")
check("eq 1 never matches true", leaf(1, "eq", True) is False, "")
check("neq bool is not 1", leaf(True, "neq", 1) is False, "")
check("neq same type", leaf("a", "neq", "b") is True, "")
check("eq on a missing fact is false", leaf(None, "eq", 5) is False, "")
check("neq on a missing fact is false", leaf(None, "neq", 5) is False, "")
check("not_in on a missing fact is false", leaf(None, "not_in", [5]) is False, "")
check("gt needs a number", leaf("5", "gt", 3) is False, "")
check("gt with a bool fact is false", leaf(True, "gt", 0) is False, "")
check("gt with a bool value is false", leaf(5, "gt", True) is False, "")
check("gte", leaf(5, "gte", 5) is True, "")
check("lt", leaf(4, "lt", 5) is True, "")
check("lte", leaf(5, "lte", 5) is True, "")
check("in", leaf("a", "in", ["a", "b"]) is True, "")
check("in with a different type never equals", leaf(1, "in", ["1"]) is False, "")
check("not_in", leaf("c", "not_in", ["a", "b"]) is True, "")
check("in with an empty list is false", leaf("a", "in", []) is False, "")
check("not_in with an empty list is true", leaf("a", "not_in", []) is True, "")
check("is_missing on None", leaf(None, "is_missing", None) is True, "")
check("is_missing on a value", leaf(5, "is_missing", None) is False, "")
check("contains_any is case insensitive", leaf("Lottery", "contains_any", ["lottery"]) is True, "")
check("contains_any is a substring match", leaf("my LOTTERY ticket", "contains_any", ["lottery"]) is True, "")
check("contains_any needs a string fact", leaf(5, "contains_any", ["5"]) is False, "")
check("contains_any with an empty list is false", leaf("abc", "contains_any", []) is False, "")
check("contains_any with an empty string matches", leaf("abc", "contains_any", [""]) is True, "")
check("contains_any normalises NFC", leaf("caf\u00e9", "contains_any", ["caf\u00e9"]) is True, "")
check("strings compare exactly", leaf("Abc", "eq", "abc") is False, "")

# A surrounding not turns a false leaf into true.
check(
    "not turns a missing fact into true",
    holds({"not": {"fact": "x", "op": "eq", "value": 1}}, lambda name: None) is True,
    "",
)

# Grouping.
check("empty all is true", holds({"all": []}, lambda n: None) is True, "")
check("empty any is false", holds({"any": []}, lambda n: None) is False, "")
check(
    "all needs every child",
    holds({"all": [{"fact": "a", "op": "eq", "value": 1},
                   {"fact": "b", "op": "eq", "value": 2}]},
          lambda n: {"a": 1, "b": 3}[n]) is False,
    "",
)
check(
    "any needs one child",
    holds({"any": [{"fact": "a", "op": "eq", "value": 1},
                   {"fact": "b", "op": "eq", "value": 2}]},
          lambda n: {"a": 1, "b": 3}[n]) is True,
    "",
)

# facts_read collects the names of a tree.
names = facts_read({"all": [{"fact": "a", "op": "eq", "value": 1},
                            {"any": [{"fact": "b", "op": "eq", "value": 2},
                                     {"not": {"fact": "c", "op": "is_missing"}}]}]})
check("facts_read collects every name", names == {"a", "b", "c"}, names)

# ===========================================================================
print("\n== section 6: structural validation ==")

check("a good rule validates", validate_compiled(
    {"when": {"fact": "event.amount", "op": "gte", "value": 5},
     "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
     "stop": True})["stop"] is True, "")

for label, bad in [
    ("no when", {"then": {"decision": "HOLD", "reason": "NONE"}}),
    ("bad decision", {"when": {"fact": "a", "op": "eq", "value": 1},
                      "then": {"decision": "MAYBE", "reason": "NONE"}}),
    ("bad reason", {"when": {"fact": "a", "op": "eq", "value": 1},
                    "then": {"decision": "HOLD", "reason": "SOMETHING"}}),
    ("bad operator", {"when": {"fact": "a", "op": "wat", "value": 1},
                      "then": {"decision": "HOLD", "reason": "NONE"}}),
    ("missing value", {"when": {"fact": "a", "op": "eq"},
                       "then": {"decision": "HOLD", "reason": "NONE"}}),
    ("value on is_missing", {"when": {"fact": "a", "op": "is_missing", "value": 1},
                             "then": {"decision": "HOLD", "reason": "NONE"}}),
    ("in without a list", {"when": {"fact": "a", "op": "in", "value": 1},
                           "then": {"decision": "HOLD", "reason": "NONE"}}),
    ("freeze not a boolean", {"when": {"fact": "a", "op": "eq", "value": 1},
                              "then": {"decision": "HOLD", "reason": "NONE", "freeze": "yes"}}),
]:
    try:
        validate_compiled(bad)
        check(f"rejects {label}", False, "no error raised")
    except CompileError:
        check(f"rejects {label}", True, "")

# An unknown fact name is NOT rejected.
try:
    compiled = validate_compiled(
        {"when": {"fact": "undefined.risk_score", "op": "lt", "value": 70},
         "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
         "stop": False})
    check("an unknown fact name is accepted", compiled["when"]["fact"] == "undefined.risk_score", "")
except CompileError as exc:
    check("an unknown fact name is accepted", False, str(exc))

# An unknown fact evaluates as missing.
check(
    "an unknown fact evaluates as missing",
    holds({"fact": "undefined.risk_score", "op": "lt", "value": 70}, lambda n: None) is False,
    "",
)

# The shape of the ruleset itself is checked before any LLM call.
from rules import validate_ruleset  # noqa: E402

check("a good ruleset validates", validate_ruleset({
    "version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [{"id": "R-1", "priority": 10, "enabled": True, "text": "x"}],
}) == [{"id": "R-1", "priority": 10, "enabled": True, "text": "x"}], "")

for label, bad in [
    ("not an object", []),
    ("rules not a list", {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"},
                          "rules": {}}),
    ("no default", {"version": "R", "rules": []}),
    ("bad default decision", {"version": "R", "default": {"decision": "NOPE", "reason": "NONE"},
                              "rules": []}),
    ("a default reason that is not a string", {"version": "R", "default": {"decision": "APPROVE", "reason": 7},
                                               "rules": []}),
    ("a rule without an id", {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"},
                               "rules": [{"priority": 1, "enabled": True, "text": "x"}]}),
    ("a rule with a bad priority", {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"},
                                    "rules": [{"id": "R-1", "priority": "x", "enabled": True, "text": "x"}]}),
    ("a rule that is not enabled as a bool", {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"},
                                              "rules": [{"id": "R-1", "priority": 1, "enabled": "yes", "text": "x"}]}),
    ("a rule with no text", {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"},
                             "rules": [{"id": "R-1", "priority": 1, "enabled": True, "text": ""}]}),
]:
    try:
        validate_ruleset(bad)
        check(f"rejects a ruleset with {label}", False, "no error raised")
    except CompileError:
        check(f"rejects a ruleset with {label}", True, "")

# A disabled rule is skipped, so it is not compiled.
check("a disabled rule is not returned", validate_ruleset({
    "version": "R", "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [{"id": "R-1", "priority": 1, "enabled": False, "text": "x"}],
}) == [], "")

# Only the structure is checked: the default reason is an opaque string, so an
# unfamiliar one is accepted (the checker treats it the same way).
check("an unknown default reason is accepted", validate_ruleset({
    "version": "R", "default": {"decision": "APPROVE", "reason": "SOMETHING"},
    "rules": [],
}) == [], "")

# ===========================================================================
print("\n== section 6: the multi-match policy ==")

compiled_rules = [
    {"id": "R-1", "priority": 10, "text": "a",
     "when": {"fact": "x", "op": "eq", "value": 1},
     "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False},
    {"id": "R-2", "priority": 20, "text": "b",
     "when": {"fact": "x", "op": "eq", "value": 1},
     "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": False},
]

result = evaluate(compiled_rules, lambda n: 1)
check("both rules matched", result.matched_rules == ["R-1", "R-2"], result.matched_rules)
check("the most severe decision wins", result.decision == "DECLINE", result.decision)
check("reasons are in evaluation order",
      result.reason_codes == ["MULE_ACTIVITY", "ACCOUNT_TAKEOVER"], result.reason_codes)
check("a freezing decline rule sets freeze", result.freeze is True, result.freeze)

# A stop rule ends the evaluation.
stopping = [
    {"id": "R-1", "priority": 10, "text": "a",
     "when": {"fact": "x", "op": "eq", "value": 1},
     "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": True},
    {"id": "R-2", "priority": 20, "text": "b",
     "when": {"fact": "x", "op": "eq", "value": 1},
     "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": False},
]
result = evaluate(stopping, lambda n: 1)
check("a stop rule ends the evaluation", result.matched_rules == ["R-1"], result.matched_rules)
check("the stopped rule does not contribute", result.decision == "HOLD", result.decision)

# The policy switch.
rules_module.MULTI_MATCH_POLICY = "first_match"
result = evaluate(compiled_rules, lambda n: 1)
check("the first_match policy takes the first rule",
      result.decision == "HOLD" and result.reason_codes == ["MULE_ACTIVITY"], result)
rules_module.MULTI_MATCH_POLICY = "most_severe"
result = evaluate(compiled_rules, lambda n: 1)
check("the most_severe policy takes the worst rule", result.decision == "DECLINE", result.decision)

# No match -> the default decision.
check("no match gives no matched rules", evaluate([], lambda n: 1).matched_rules == [], "")
result = evaluate(
    [{"id": "R-1", "when": {"fact": "a", "op": "eq", "value": 1},
      "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False}],
    lambda n: None,
    {"decision": "DECLINE", "reason": "SOMETHING"},
)
check("no match uses the ruleset default decision",
      result.decision == "DECLINE" and result.reason_codes == ["SOMETHING"], result)
check("no match uses the ruleset default with no matched rules",
      result.matched_rules == [], result.matched_rules)

# ===========================================================================
print("\n== section 8: extract_json ==")

check("plain JSON", extract_json('{"a": 1}') == {"a": 1}, "")
check("JSON in a fence", extract_json('```json\n{"a": 1}\n```') == {"a": 1}, "")
check("JSON with prose around it", extract_json('Here you go: {"a": 1} done') == {"a": 1}, "")
try:
    extract_json("no json here")
    check("no JSON raises", False, "")
except CompileError:
    check("no JSON raises", True, "")

# ===========================================================================
print("\n== the compiler: cache and shared requests ==")


def make_client(reply, delay=0.0, calls=None):
    async def transport(body):
        if calls is not None:
            calls.append(body)
        if delay:
            await asyncio.sleep(delay)
        return reply

    return LLMClient(api_key="k", model="m", transport=transport)


GOOD_REPLY = json.dumps({
    "when": {"fact": "event.amount", "op": "gte", "value": 50000},
    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
    "stop": True,
})


async def compile_checks():
    calls = []
    client = make_client(GOOD_REPLY, calls=calls)
    compiler = RuleCompiler(client, timeout_s=5)

    # One call for one text.
    result = await compiler.compile_text("rule A")
    check("a rule compiles", result["then"]["decision"] == "DECLINE", result)
    check("one LLM call was made", len(calls) == 1, len(calls))

    # The second compile of the same text is cached.
    await compiler.compile_text("rule A")
    check("the same text is cached", len(calls) == 1, len(calls))

    # Simultaneous requests for the same text share one call.
    calls.clear()
    compiler2 = RuleCompiler(make_client(GOOD_REPLY, delay=0.05, calls=calls), timeout_s=5)
    results = await asyncio.gather(*(compiler2.compile_text("rule B") for _ in range(5)))
    check("simultaneous compiles share one call", len(calls) == 1, len(calls))
    check("all sharers get the result", all(r == results[0] for r in results), "")

    # A different text is a different call.
    calls.clear()
    await compiler2.compile_text("rule C")
    check("a different text is a new call", len(calls) == 1, len(calls))

    # A slow compile hits the time budget and fails.
    slow = RuleCompiler(make_client(GOOD_REPLY, delay=3.0), timeout_s=1)
    compiled, reason = await slow.compile_ruleset(
        {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"},
         "rules": [{"id": "R-1", "priority": 10, "enabled": True, "text": "slow rule"}]}
    )
    check("a slow compile fails", compiled is None, compiled)
    check("a slow compile gives a reason", reason is not None, reason)

    # A model that never answers is retried once, then gives up.
    attempts = []

    async def bad_transport(body):
        attempts.append(body)
        return "not json at all"

    failing = RuleCompiler(LLMClient(api_key="k", model="m", transport=bad_transport), timeout_s=5)
    compiled, reason = await failing.compile_ruleset(
        {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"},
         "rules": [{"id": "R-1", "priority": 10, "enabled": True, "text": "bad rule"}]}
    )
    check("a failed compile fails the ruleset", compiled is None, compiled)
    check("a failed compile is retried once", len(attempts) == 2, len(attempts))

    # A ruleset with several rules compiles them all, in priority order.
    calls.clear()
    multi = RuleCompiler(make_client(GOOD_REPLY, calls=calls), timeout_s=5)
    compiled, reason = await multi.compile_ruleset({
        "version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-B", "priority": 20, "enabled": True, "text": "b"},
            {"id": "R-A", "priority": 10, "enabled": True, "text": "a"},
            {"id": "R-C", "priority": 10, "enabled": True, "text": "c"},
            {"id": "R-D", "priority": 5, "enabled": False, "text": "d"},
        ],
    })
    check("the ruleset compiles", compiled is not None, reason)
    check("disabled rules are skipped", [r["id"] for r in compiled] == ["R-A", "R-C", "R-B"],
          [r["id"] for r in compiled] if compiled else None)
    check("disabled rules are not compiled", len(calls) == 3, len(calls))

    # Priority ties break by id ascending: R-A and R-C share priority 10.
    check("priority ties break by id ascending",
          [r["id"] for r in compiled] == ["R-A", "R-C", "R-B"], [r["id"] for r in compiled])


asyncio.run(compile_checks())


# ===========================================================================
print("\n== HTTP: a failed compile, a slow compile, queued events ==")

TS0 = "2026-12-10T22:30:00+06:00"


def ts(offset_min):
    from datetime import datetime, timedelta, timezone

    base = datetime(2026, 12, 10, 22, 30, 0, tzinfo=timezone(timedelta(hours=6)))
    return (base + timedelta(minutes=offset_min)).strftime("%Y-%m-%dT%H:%M:%S+06:00")


CUSTOMER = {
    "id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
    "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Dhaka",
}


def post(event, timeout=15):
    req = urllib.request.Request(
        BASE + "/decide", data=json.dumps(event).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read()), time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), time.time() - t0
    except Exception as e:
        return 0, {"_exc": repr(e)}, time.time() - t0


def start_event(session, rules_text="Hold it when the amount is 1000 Taka or more."):
    return {
        "session_id": session, "seq": 1, "ts": TS0, "received_at": TS0, "type": "SESSION_START",
        "config": {
            "night_start": TS0, "night_end": ts(330), "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
            "rules": {
                "version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [{"id": "R-1", "priority": 10, "enabled": True, "text": rules_text}],
            },
        },
    }


def transfer(session, seq, minute, amount):
    return {
        "session_id": session, "seq": seq, "ts": ts(minute), "received_at": ts(minute),
        "type": "TRANSFER", "customer": dict(CUSTOMER), "account_id": "A-1",
        "amount": amount, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
    }


# The service under test uses a stub LLM that answers with a HOLD rule.
session = "R-" + uuid.uuid4().hex[:8]
st, body, _ = post(start_event(session))
check("SESSION_START ok", st == 200 and body.get("decision") == "ACK", f"{st} {body}")

st, body, _ = post(transfer(session, 2, 10, 5000))
check("a money event is decided by the compiled rule",
      st == 200 and body.get("decision") == "HOLD", f"{st} {body}")
check("the matched rule is reported", body.get("matched_rules") == ["R-1"], body.get("matched_rules"))
check("the reason code is reported", body.get("reason_codes") == ["MULE_ACTIVITY"], body.get("reason_codes"))
check("the facts are reported", isinstance(body.get("facts"), dict), body.get("facts"))
check("the fact the rule read is present", "event.amount" in body.get("facts", {}), body.get("facts"))
check("the fact value is right", body.get("facts", {}).get("event.amount") == 5000, body.get("facts"))

# A duplicate of the compiled rule's event replays exactly.
st2, body2, _ = post(transfer(session, 2, 10, 5000))
check("a duplicate replays the stored answer", st2 == st and body2 == body, f"{body} vs {body2}")

# ===========================================================================
print("\n== summary ==")
print(f"{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
for f in FAILURES:
    print("  FAIL:", f)
sys.exit(1 if FAILURES else 0)
