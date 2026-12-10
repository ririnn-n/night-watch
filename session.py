"""Per-session state and event ordering for Night Watch (SPEC.md sections 2-3).

The processing core here is *synchronous*: :meth:`Session.process` takes an
already validated event and mutates state, returning the stored response.  The
async waiting logic (gap holds, gap timeouts) lives in :mod:`app`; this module
only exposes the primitives it needs.

Section 2 and 3 responsibilities implemented here:

* per-session isolation (one session == one night)
* strict seq ordering with held (awaited) requests
* gap timeout -> the missing seq's slot is given up
* duplicates -> the EXACT stored first response is replayed
* PAYLOAD_MISMATCH (409) when a seq repeats with a different payload
* STALE_SEQ (409) when an event arrives after the night moved past its seq
* COMPILATION_FAILED (422) for uncompilable rulesets, which still takes the
  seq's turn and is stored like any other answer
"""

from __future__ import annotations

import asyncio
import copy
import time
from dataclasses import dataclass
from typing import Any, Optional

from ledger import Ledger
from pipeline import Pipeline
from validation import (
    COMPILATION_FAILED,
    MONEY_TYPES,
    PAYLOAD_MISMATCH,
    UNKNOWN_ACCOUNT,
    ValidationError,
    is_int,
    payload_fingerprint,
)

# --------------------------------------------------------------------------
# Responses
# --------------------------------------------------------------------------

#: The plain ACK used by every non-money event for now (section 4).
ACK_BODY = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def ack_body() -> dict:
    return copy.deepcopy(ACK_BODY)


@dataclass
class StoredResponse:
    """A response that was already produced for a given seq."""

    status: int
    body: Any
    fingerprint: str


class Session:
    """State of one night.

    Attributes:
        session_id: the session this state belongs to.
        next_seq: the seq the session is currently waiting for.
        history: processed events in seq order (money-rule events only are
            needed for the feature layer, but we keep every processed event
            that can contribute to a feature).
        responses: seq -> StoredResponse for every seq that produced a
            response (including 422 and ACK).
        given_up: seqs whose slot was abandoned after the gap timeout.
    """

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.started = False
        self.config: dict = {}
        self.accounts: dict[str, dict] = {}
        self.rules: Optional[dict] = None
        self.rules_ok = False
        self.next_seq = 1
        self.history: list[dict] = []
        self.responses: dict[int, StoredResponse] = {}
        self.given_up: set[int] = set()
        #: seqs whose request has arrived (processed or still waiting).
        self.arrived: set[int] = set()
        #: Money state (balances, holds, freezes, hold capacity).
        self.ledger = Ledger({}, 0)
        #: Section 5 decision pipeline.
        self.pipeline = Pipeline(self.ledger)
        #: When the currently awaited seq started missing (gap clock).
        self._gap_started_at: Optional[float] = None
        #: Wakes requests that wait for an earlier seq.
        self._changed = asyncio.Event()

    # -- helpers ---------------------------------------------------------

    @property
    def gap_timeout_ms(self) -> int:
        value = self.config.get("gap_timeout_ms", 1500)
        return value if is_int(value) and value >= 0 else 1500

    def known_accounts(self) -> set[str]:
        return set(self.accounts.keys())

    # -- section 2 / 3 primitives ----------------------------------------

    def check_known_account(self, event: dict) -> None:
        """Raise ValidationError(UNKNOWN_ACCOUNT) for unknown money accounts."""
        etype = event["type"]
        if etype in MONEY_TYPES:
            if event["account_id"] not in self.accounts:
                raise ValidationError(UNKNOWN_ACCOUNT, f"unknown account {event['account_id']}")
        if etype == "TRANSFER" and event["rail"] == "INTERNAL":
            cp = event["counterparty"]["account_id"]
            if cp not in self.accounts:
                raise ValidationError(UNKNOWN_ACCOUNT, f"unknown INTERNAL counterparty {cp}")

    def duplicate_response(self, event: dict) -> Optional[StoredResponse]:
        """Return the stored answer if ``event``'s seq was already processed."""
        stored = self.responses.get(event["seq"])
        if stored is None:
            return None
        if stored.fingerprint != payload_fingerprint(event):
            raise ValidationError(PAYLOAD_MISMATCH, "seq already stored with a different payload")
        return stored

    def is_stale(self, seq: int) -> bool:
        """True when the night already moved past ``seq`` without processing it."""
        return seq < self.next_seq or seq in self.given_up

    def give_up_slot(self, seq: int) -> None:
        """Abandon a seq whose event never arrived (gap timeout).

        The slot is never processed, is not in history and has no money
        effect.  A late copy of that seq is answered with STALE_SEQ.
        """
        if seq in self.responses:
            return
        self.given_up.add(seq)
        if seq >= self.next_seq:
            self.next_seq = seq + 1

    def notify(self) -> None:
        """Wake every waiting request: ``next_seq`` has moved."""
        self._changed.set()
        self._changed = asyncio.Event()

    async def wait_for_change(self, timeout: float) -> None:
        """Sleep until ``next_seq`` moves, or for at most ``timeout`` seconds."""
        try:
            await asyncio.wait_for(self._changed.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    def gap_deadline(self) -> Optional[float]:
        """Monotonic deadline for the currently awaited seq.

        The gap timeout is measured from the moment the gap was *first*
        observed, not per waiting request and not per missing seq, so
        several requests waiting for the same missing seq share one deadline
        and a cascade of consecutive missing seqs cannot extend the wait
        indefinitely.  The clock is reset only when a seq actually arrives
        and is processed.

        Returns ``None`` when nothing is missing.
        """
        if self._gap_started_at is None:
            self._gap_started_at = time.monotonic()
        return self._gap_started_at + self.gap_timeout_ms / 1000.0

    def clear_gap(self) -> None:
        """A seq arrived and was processed; stop the gap clock."""
        self._gap_started_at = None

    # -- processing core (synchronous) ----------------------------------

    def process(self, event: dict) -> StoredResponse:
        """Process a validated, non-duplicate event.  Synchronous.

        The event's seq must be the one the session is waiting for; the
        caller (``app``) guarantees that by holding out-of-order requests.
        The seq check is repeated here because the session state is shared
        between concurrently awaiting requests.
        """
        seq = event["seq"]
        fingerprint = payload_fingerprint(event)

        status, body = self._process_event(event)

        stored = StoredResponse(status=status, body=body, fingerprint=fingerprint)
        self.responses[seq] = stored
        self.next_seq = seq + 1
        self.clear_gap()
        self.notify()
        return stored

    def _process_event(self, event: dict) -> tuple[int, Any]:
        etype = event["type"]

        if etype == "SESSION_START":
            return self._process_session_start(event)
        if etype == "RULES_UPDATE":
            return self._process_rules_update(event)

        if etype == "ANALYST_VERDICT":
            # A verdict resolves an open HOLD; it is not a money event of its
            # own but it still enters the history.
            referenced = next((e for e in self.history if e["seq"] == event["ref_seq"]), None)
            self.pipeline.apply_verdict(event, referenced)
            self.history.append(event)
            return 200, ack_body()

        if etype in MONEY_TYPES:
            # Money events go through the section 5 pipeline.  The response
            # is computed against the history *before* this event, then the
            # event joins the history.
            body = self.pipeline.process_money_event(event, self.history, self.rules)
            self.history.append(event)
            return 200, body

        # Every other type is a normal event: it enters history and ACKs.
        self.history.append(event)
        if etype == "SESSION_END":
            self.ended = True
        return 200, ack_body()

    def _process_session_start(self, event: dict) -> tuple[int, Any]:
        config = event["config"]
        self.started = True
        self.config = config
        self.accounts = {a["account_id"]: a for a in config.get("accounts", [])}
        hold_capacity = config.get("hold_capacity_per_hour", 0)
        self.ledger = Ledger(self.accounts, hold_capacity if is_int(hold_capacity) else 0)
        self.pipeline = Pipeline(self.ledger)
        try:
            self.rules, self.rules_ok = compile_rules(config.get("rules"))
        except ValueError:
            # 422 COMPILATION_FAILED.  The night exists, no rules are live.
            self.rules = None
            self.rules_ok = False
            return 422, {"error": COMPILATION_FAILED}
        return 200, ack_body()

    def _process_rules_update(self, event: dict) -> tuple[int, Any]:
        try:
            rules, ok = compile_rules(event.get("rules"))
        except ValueError:
            # Previous ruleset stays.  Still takes the seq's turn.
            return 422, {"error": COMPILATION_FAILED}
        if ok:
            self.rules = rules
            self.rules_ok = True
        return 200, ack_body()


# --------------------------------------------------------------------------
# Rule compilation (section 6 groundwork)
# --------------------------------------------------------------------------

class CompileError(ValueError):
    """Raised when a ruleset cannot be compiled."""


def compile_rules(raw: Any) -> tuple[dict, bool]:
    """Compile a ruleset.

    Returns ``(compiled, ok)``.  ``ok`` is False when the ruleset is
    structurally invalid (no version / default / rules).  In this build the
    rule *text* is not yet translated, so textual rules compile to a
    no-op condition; only structural problems are rejected.
    """
    if not isinstance(raw, dict):
        raise CompileError("ruleset must be an object")
    if "rules" not in raw or not isinstance(raw["rules"], list):
        raise CompileError("ruleset.rules must be a list")
    default = raw.get("default")
    if not isinstance(default, dict):
        raise CompileError("ruleset.default must be an object")
    decision = default.get("decision")
    if decision not in ("APPROVE", "HOLD", "DECLINE"):
        raise CompileError("bad default decision")
    if not isinstance(default.get("reason"), str):
        raise CompileError("bad default reason")

    compiled_rules = []
    for rule in raw["rules"]:
        if not isinstance(rule, dict):
            raise CompileError("rule must be an object")
        rid = rule.get("id")
        if not isinstance(rid, str) or not rid:
            raise CompileError("rule.id must be a non-empty string")
        priority = rule.get("priority")
        if not is_int(priority):
            raise CompileError(f"rule {rid} priority must be an integer")
        enabled = rule.get("enabled")
        if not isinstance(enabled, bool):
            raise CompileError(f"rule {rid} enabled must be a boolean")
        text = rule.get("text")
        if not isinstance(text, str):
            raise CompileError(f"rule {rid} text must be a string")
        compiled_rules.append(
            {
                "id": rid,
                "priority": priority,
                "enabled": enabled,
                "text": text,
                # Section 6 rule-text compilation arrives with the rule engine.
                "when": None,
                "then": {"decision": decision, "reason": default["reason"], "freeze": False},
                "stop": False,
            }
        )

    compiled_rules.sort(key=lambda r: (r["priority"], r["id"]))
    return (
        {
            "version": raw.get("version"),
            "default": {"decision": decision, "reason": default["reason"]},
            "rules": compiled_rules,
        },
        True,
    )


# --------------------------------------------------------------------------
# Session registry
# --------------------------------------------------------------------------


class SessionRegistry:
    """All sessions of the running process, keyed by ``session_id``."""

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}

    def get(self, session_id: str) -> Session:
        session = self._sessions.get(session_id)
        if session is None:
            session = Session(session_id)
            self._sessions[session_id] = session
        return session

    def exists(self, session_id: str) -> bool:
        return session_id in self._sessions

    def drop(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
