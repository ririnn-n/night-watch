"""Decision pipeline for Night Watch (SPEC.md sections 4 and 5).

Implements the seven steps of section 5 for a valid, new money event:

1. Money-in: credit the amount (even if frozen); APPROVE, reasons ["NONE"],
   matched [], actions [], balance_after.  No rules.
2. Account frozen -> DECLINE ["ACCOUNT_FROZEN"], matched [], actions [].
3. Available balance < amount -> DECLINE ["INSUFFICIENT_FUNDS"].
4. Evaluate the live rules (section 6).
5. Decision HOLD but the Dhaka hour's capacity is used up -> APPROVE with
   reason_codes ["HOLD_CAPACITY_EXCEEDED"], matched_rules unchanged.
6. Final DECLINE and a matched DECLINE rule has freeze=true -> actions
   [FREEZE] and the account is frozen forever.
7. Apply the money, set balance_after, store the response under the seq.

Also handles ANALYST_VERDICT against an open HOLD (section 5, line 72):
FRAUD releases the reservation back to the sender and marks the
counterparty account as confirmed fraud forever; LEGIT captures the
reservation (final debit) and credits the receiver for an INTERNAL
transfer.  A repeat verdict changes nothing.

The rule engine is a stub for now: it returns the ruleset's default
decision and default reason with no matched rules.  Because no rule matches,
no rule reads any fact and the response carries no ``facts``.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Optional

import rules as rules_module
from features import compute_facts
from ledger import Ledger
from validation import MONEY_IN_TYPES, MONEY_OUT_TYPES, is_int

MONEY_OUT = set(MONEY_OUT_TYPES)
MONEY_IN = set(MONEY_IN_TYPES)

#: System reason codes (section 4).
ACCOUNT_FROZEN = "ACCOUNT_FROZEN"
INSUFFICIENT_FUNDS = "INSUFFICIENT_FUNDS"
HOLD_CAPACITY_EXCEEDED = "HOLD_CAPACITY_EXCEEDED"

#: Fraud reason codes (section 4).
ACCOUNT_TAKEOVER = "ACCOUNT_TAKEOVER"
MULE_ACTIVITY = "MULE_ACTIVITY"
SOCIAL_ENGINEERING_SCAM = "SOCIAL_ENGINEERING_SCAM"
CARD_TESTING = "CARD_TESTING"
DORMANT_REACTIVATION = "DORMANT_REACTIVATION"
NONE = "NONE"

SEVERITY = {"DECLINE": 3, "HOLD": 2, "APPROVE": 1}


# --------------------------------------------------------------------------
# Rule engine stub (section 6)
# --------------------------------------------------------------------------


@dataclass
class RuleResult:
    """Outcome of evaluating the live ruleset."""

    decision: str
    reason_codes: list[str]
    matched_rules: list[str]
    facts: dict[str, Any] = field(default_factory=dict)
    freeze: bool = False


def evaluate_rules(
    rules: Optional[dict], current: dict, history: list[dict], ledger: Ledger
) -> RuleResult:
    """Evaluate the live ruleset against the current event.

    ``rules`` is the live ruleset as stored by the session: a dict with the
    compiled rules under ``compiled``.  A ruleset that failed to compile
    leaves no rules live, so every engine-reaching event falls back to the
    ruleset default (APPROVE / NONE).
    """
    compiled = (rules or {}).get("compiled") or []
    default = (rules or {}).get("default") or {}

    if not compiled:
        # No live rules: the ruleset default decides.
        return RuleResult(
            decision=default.get("decision", "APPROVE"),
            reason_codes=[default.get("reason", NONE)],
            matched_rules=[],
        )

    # The facts the rules read, computed once and cached for this event.
    available = ledger.available_balance(current["account_id"])
    cache: dict[str, Any] = {}

    def get_fact(name: str) -> Any:
        if name not in cache:
            cache[name] = compute_facts(
                current, history, [name], available, confirmed_fraud=ledger.confirmed_fraud
            )[name]
        return cache[name]

    result = rules_module.evaluate(compiled, get_fact, default)

    return RuleResult(
        decision=result.decision,
        reason_codes=list(result.reason_codes),
        matched_rules=list(result.matched_rules),
        freeze=result.freeze,
    )


def rules_read_facts(rules: Optional[dict]) -> list[str]:
    """Names of the facts read by any ENABLED rule of the live ruleset.

    A disabled rule is skipped completely, so its facts are not included.
    """
    compiled = (rules or {}).get("compiled") or []
    names: list[str] = []
    seen: set[str] = set()
    for rule in compiled:
        for name in rules_module.facts_read(rule["when"]):
            if name not in seen:
                seen.add(name)
                names.append(name)
    return names


def build_facts(
    rules: Optional[dict],
    current: dict,
    history: list[dict],
    ledger: Ledger,
    available_balance: int,
) -> dict[str, Any]:
    """Facts for the response (section 4).

    Contains every built-in fact and ``f.*`` feature read by any ENABLED
    rule of the live ruleset, even if that rule was skipped by an earlier
    stop.  Facts for disabled rules, for ``event.*`` fields and for features
    no rule reads are never included.

    The stub ruleset reads nothing, so this is empty until section 6 lands.
    """
    names = rules_read_facts(rules)
    if not names:
        return {}
    return compute_facts(
        current,
        history,
        names,
        available_balance,
        confirmed_fraud=ledger.confirmed_fraud,
    )


# --------------------------------------------------------------------------
# Response builders (section 4)
# --------------------------------------------------------------------------


def money_response(
    decision: str,
    reason_codes: list[str],
    matched_rules: list[str],
    actions: list[dict],
    balance_after: int,
    facts: Optional[dict],
    explanation: str,
) -> dict:
    body: dict[str, Any] = {
        "decision": decision,
        "reason_codes": list(reason_codes),
        "matched_rules": list(matched_rules),
        "actions": copy.deepcopy(actions),
        "balance_after": balance_after,
    }
    if facts is not None:
        body["facts"] = facts
    body["explanation"] = explanation
    return body


def ack_response() -> dict:
    return {
        "decision": "ACK",
        "reason_codes": [NONE],
        "matched_rules": [],
        "actions": [],
    }


# --------------------------------------------------------------------------
# The pipeline
# --------------------------------------------------------------------------


class Pipeline:
    """Runs money events through the section 5 steps."""

    def __init__(self, ledger: Ledger) -> None:
        self.ledger = ledger

    # -- money events ----------------------------------------------------

    def process_money_event(self, event: dict, history: list[dict], rules: Optional[dict]) -> dict:
        """Run a valid, new money event through steps 1-7.

        ``history`` is the night's processed-event history (the current
        event is not yet in it).
        """
        etype = event["type"]
        account_id = event["account_id"]
        amount = event["amount"]

        # -- Step 1: money-in ------------------------------------------------
        if etype in MONEY_IN:
            # Credit even if the account is frozen.
            self.ledger.credit(account_id, amount)
            balance_after = self.ledger.available_balance(account_id)
            return money_response(
                decision="APPROVE",
                reason_codes=[NONE],
                matched_rules=[],
                actions=[],
                balance_after=balance_after,
                facts={},
                explanation=f"money-in of {amount} credited to {account_id}.",
            )

        # -- Step 2: frozen account -----------------------------------------
        if self.ledger.is_frozen(account_id):
            balance_after = self.ledger.available_balance(account_id)
            return money_response(
                decision="DECLINE",
                reason_codes=[ACCOUNT_FROZEN],
                matched_rules=[],
                actions=[],
                balance_after=balance_after,
                facts={},
                explanation=f"account {account_id} is frozen.",
            )

        # -- Step 3: insufficient funds --------------------------------------
        available = self.ledger.available_balance(account_id)
        if available < amount:
            return money_response(
                decision="DECLINE",
                reason_codes=[INSUFFICIENT_FUNDS],
                matched_rules=[],
                actions=[],
                balance_after=available,
                facts={},
                explanation=(
                    f"available balance {available} is below the amount {amount}."
                ),
            )

        # -- Step 4: evaluate the live rules --------------------------------
        # The facts are computed from the available balance just before this
        # event's money is applied.
        facts = build_facts(rules, event, history, self.ledger, available)
        result = evaluate_rules(rules, event, history, self.ledger)
        if result.facts:
            facts = result.facts

        decision = result.decision
        reason_codes = list(result.reason_codes)
        matched_rules = list(result.matched_rules)
        freeze = result.freeze

        # -- Step 5: hold capacity -------------------------------------------
        if decision == "HOLD" and not self.ledger.hold_capacity_available(event["ts"]):
            decision = "APPROVE"
            reason_codes = [HOLD_CAPACITY_EXCEEDED]
            # matched_rules stays unchanged.

        # -- Step 6: freeze on decline ---------------------------------------
        actions: list[dict] = []
        if decision == "DECLINE" and freeze:
            actions = [{"type": "FREEZE", "account_id": account_id}]
            self.ledger.freeze(account_id)

        # -- Step 7: apply the money -----------------------------------------
        if decision == "APPROVE":
            self.ledger.debit(account_id, amount)
            # An approved INTERNAL transfer credits the receiver immediately.
            self.ledger.credit_internal_receiver(event)
        elif decision == "HOLD":
            # A HOLD reserves the money: the available balance drops.
            self.ledger.open_hold(
                seq=event["seq"],
                account_id=account_id,
                amount=amount,
                event=event,
                ts=event["ts"],
            )

        balance_after = self.ledger.available_balance(account_id)
        return money_response(
            decision=decision,
            reason_codes=reason_codes,
            matched_rules=matched_rules,
            actions=actions,
            balance_after=balance_after,
            facts=facts,
            explanation=self._explain(decision, reason_codes, matched_rules, facts),
        )

    @staticmethod
    def _explain(
        decision: str,
        reason_codes: list[str],
        matched_rules: list[str],
        facts: dict,
    ) -> str:
        parts = [f"{decision}"]
        if matched_rules:
            parts.append("by " + ", ".join(matched_rules))
        if reason_codes:
            parts.append("(" + ", ".join(reason_codes) + ")")
        text = " ".join(parts)
        if facts:
            rendered = ", ".join(f"{k}={v}" for k, v in facts.items())
            text += f"; facts: {rendered}."
        return text

    # -- analyst verdicts -------------------------------------------------

    def apply_verdict(self, event: dict) -> Optional[dict]:
        """Apply an ANALYST_VERDICT to the hold it references.

        Returns the effect dict, or ``None`` when the verdict has no effect
        (the referenced seq was never processed, was given up, is in the
        future, is not money, is not a HOLD, or was already resolved).
        """
        ref_seq = event.get("ref_seq")
        if not is_int(ref_seq):
            return None
        verdict = event.get("verdict")
        if verdict not in ("FRAUD", "LEGIT"):
            return None
        # The ledger decides what the verdict means.  A FRAUD verdict confirms
        # the payee of the referenced TRANSFER even when there is no open hold
        # for it (the hold was already resolved, or the transfer was declined
        # and never held), so the verdict is always handed over.
        return self.ledger.apply_verdict(ref_seq, verdict)
