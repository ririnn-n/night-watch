"""Compiles spoken rulesets and evaluates them (Rule Language section 1).

Reading order for each rule text: cache, then ``rule_parser`` when it is sure, then the optional AI
translator (``rule_ai.translate``), then the parser's best guess. A rule nobody can read never matches;
the rest of the ruleset still works, which costs less than refusing the whole update with a 422.
"""

from __future__ import annotations

import asyncio
import logging
import unicodedata
from typing import Any, Callable, Optional

from features import FEATURES
from rule_parser import parse_rule
from rule_ai import translate as ai_translate   # async (text) -> rule dict, or None when switched off

log = logging.getLogger("night_watch.rules")

#: Keeps a slow AI answer far from the 8 s limit of the request.
AI_TIMEOUT_S = 5.0

BUILT_INS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg", "counterparty.is_new",
    "counterparty.first_seen_days", "counterparty.confirmed_fraud", "counterparty.mins_since_beneficiary_add"}

#: How several matching rules combine (clarified by the organizers on 10 Dec): the strictest decision wins,
#: and only the rules with that decision give their reasons, each listed once, in evaluation order.
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}

_cache: dict[str, dict] = {}
_running: dict[str, asyncio.Task] = {}


# ------------------------------------------------------------------ compiling
async def prepare(ruleset: dict) -> None:
    """Translate every enabled rule the parser is not sure about, in parallel. Safe to call early."""
    texts = {r["text"] for r in ruleset["rules"] if r["enabled"]}
    pending = []
    for text in texts - _cache.keys():
        rule, sure = parse_rule(text)
        if sure:
            _cache[text] = rule
        elif ai_translate is None:
            _remember_guess(text, rule)
        else:
            if text not in _running:
                _running[text] = asyncio.create_task(_ask_ai(text, rule))
            pending.append(_running[text])
    if pending:
        await asyncio.gather(*pending)


async def _ask_ai(text: str, guess: Optional[dict]) -> None:
    try:
        rule = await asyncio.wait_for(ai_translate(text), AI_TIMEOUT_S)
        if rule is None:
            _remember_guess(text, guess)
        else:
            _cache[text] = rule
    except Exception:
        log.exception("AI translation failed: %s", text)
        _remember_guess(text, guess)
    finally:
        _running.pop(text, None)


def _remember_guess(text: str, guess: Optional[dict]) -> None:
    log.warning("rule not fully understood (%s): %s", "using best guess" if guess else "it will never match", text)
    _cache[text] = guess or {"when": {"any": []}, "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "stop": False}


def compiled(text: str) -> dict:
    """The exact rule for a text. ``prepare`` normally ran before; if not, use the parser alone."""
    if text not in _cache:
        rule, sure = parse_rule(text)
        if sure:
            _cache[text] = rule
        else:
            _remember_guess(text, rule)
    return _cache[text]


def enabled_rules(ruleset: dict) -> list[dict]:
    """Enabled rules in evaluation order, with their exact meaning."""
    live = sorted((r for r in ruleset["rules"] if r["enabled"]), key=lambda r: (r["priority"], r["id"]))
    return [{"id": r["id"], **compiled(r["text"])} for r in live]


# ------------------------------------------------------------------ facts
def facts_of(condition: dict) -> set[str]:
    for group in ("all", "any"):
        if group in condition:
            return set().union(*(facts_of(c) for c in condition[group]))
    if "not" in condition:
        return facts_of(condition["not"])
    return {condition["fact"]}


def is_reported(name: str) -> bool:
    """Built-in facts and features of the keyword table; never event.* or unknown names."""
    return name in BUILT_INS or name in FEATURES


def facts_read(rules: list[dict]) -> list[str]:
    return sorted(n for n in set().union(*(facts_of(r["when"]) for r in rules)) if is_reported(n))


# ------------------------------------------------------------------ evaluating
def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _same_type(a: Any, b: Any) -> bool:
    return (_is_number(a) and _is_number(b)) or type(a) is type(b)


def _equal(a: Any, b: Any) -> bool:
    return _same_type(a, b) and a == b


def _fold(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def compare(fact: Any, op: str, value: Any) -> bool:
    """One leaf. Everything except is_missing is false for a missing or mistyped fact."""
    if op == "is_missing":
        return fact is None
    if fact is None:
        return False
    if op == "eq":
        return _equal(fact, value)
    if op == "neq":
        return _same_type(fact, value) and fact != value
    if op == "in":
        return any(_equal(fact, v) for v in value)
    if op == "not_in":
        return not any(_equal(fact, v) for v in value)
    if op == "contains_any":
        return isinstance(fact, str) and any(isinstance(v, str) and _fold(v) in _fold(fact) for v in value)
    if not (_is_number(fact) and _is_number(value)):
        return False
    if op == "gt":
        return fact > value
    if op == "gte":
        return fact >= value
    if op == "lt":
        return fact < value
    if op == "lte":
        return fact <= value
    raise ValueError(f"unknown operator {op}")


def is_true(condition: dict, read: Callable[[str], Any]) -> bool:
    if "all" in condition:
        return all(is_true(c, read) for c in condition["all"])
    if "any" in condition:
        return any(is_true(c, read) for c in condition["any"])
    if "not" in condition:
        return not is_true(condition["not"], read)
    return compare(read(condition["fact"]), condition["op"], condition.get("value"))


def combine(matched: list[dict]) -> tuple[str, list[str], bool]:
    """Decision, reason codes and freeze of several matched rules."""
    decision = max((r["then"]["decision"] for r in matched), key=SEVERITY.__getitem__)
    reasons = list(dict.fromkeys(
        r["then"]["reason"] for r in matched if r["then"]["decision"] == decision and r["then"]["reason"] != "NONE"))
    freeze = any(r["then"]["decision"] == "DECLINE" and r["then"]["freeze"] for r in matched)
    return decision, reasons or ["NONE"], freeze


def evaluate(rules: list[dict], default: dict, read: Callable[[str], Any]) -> tuple[str, list[str], list[str], bool]:
    """Returns decision, reason codes, matched rule ids and freeze."""
    matched = []
    for rule in rules:
        if is_true(rule["when"], read):
            matched.append(rule)
            if rule["stop"]:
                break
    if not matched:
        return default["decision"], [default["reason"]], [], False
    decision, reasons, freeze = combine(matched)
    return decision, reasons, [r["id"] for r in matched], freeze
