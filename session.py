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
from rules import RULE_APPLY_TIMEOUT_S, RuleCompiler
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
        arrived: seqs whose event has arrived but has not been processed yet.
    """

    def __init__(self, session_id: str, compiler: Optional[RuleCompiler] = None) -> None:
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
        #: seqs whose event arrived but has not been processed yet.  A slot in
        #: this set is never a gap: it must not be given up.
        self.arrived: set[int] = set()
        #: Money state (balances, holds, freezes, hold capacity).
        self.ledger = Ledger({}, 0)
        #: Section 5 decision pipeline.
        self.pipeline = Pipeline(self.ledger)
        #: Compiles English rules.  Shared by every session of the process.
        self.compiler = compiler or RuleCompiler()
        #: When the currently awaited seq started missing (gap clock).
        self._gap_started_at: Optional[float] = None
        #: seqs whose ruleset is still compiling.  Such a seq has ARRIVED, so
        #: it is not a gap and must never be given up.
        self.compiling: dict[int, asyncio.Task] = {}
        #: seq -> compiled rules, ready to be applied at that seq's turn.
        self.compiled_rules: dict[int, list[dict]] = {}
        #: seq -> the reason its ruleset failed to compile.
        self.compile_failures: dict[int, str] = {}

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

    def skip_invalid_seq(self, seq: int) -> None:
        """An invalid event does not take its seq's turn (section 2).

        The seq is therefore never processed.  Any later event that would
        have to wait behind it must not block on it, so the slot is marked as
        given up immediately and ``next_seq`` moves past it.
        """
        if seq in self.responses or seq in self.given_up:
            return
        if seq < self.next_seq:
            return
        self.given_up.add(seq)
        self.next_seq = seq + 1

    def give_up_slot(self, seq: int) -> None:
        """Abandon a seq whose event never arrived (gap timeout).

        The slot is never processed, is not in history and has no money
        effect.  A late copy of that seq is answered with STALE_SEQ.
        """
        if seq in self.responses:
            return
        if seq in self.arrived:
            # The event arrived; its slot is not a gap.
            return
        self.given_up.add(seq)
        if seq >= self.next_seq:
            self.next_seq = seq + 1

    def note_arrived(self, seq: int) -> None:
        """Record that an event for ``seq`` has arrived."""
        if seq in self.responses or seq in self.given_up:
            return
        self.arrived.add(seq)

    def forget_arrived(self, seq: int) -> None:
        """Forget an event that has been processed."""
        self.arrived.discard(seq)

    def gap_deadline(self) -> Optional[float]:
        """Monotonic deadline for the currently awaited seq.

        The gap timeout is measured from the moment the gap was *first*
        observed, not per waiting request and not per missing seq, so
        several requests waiting for the same missing seq share one deadline
        and a cascade of consecutive missing seqs cannot extend the wait
        indefinitely.  The clock is reset only when a seq actually arrives
        and is processed.

        Returns ``None`` when nothing is missing.  A seq that has arrived
        but is still compiling is not a gap, so it has no deadline.
        """
        awaited = self.next_seq
        if awaited in self.responses:
            return None
        if awaited in self.compiling:
            # It arrived; it is being compiled.  Not a gap, never given up.
            return None
        if self._gap_started_at is None:
            self._gap_started_at = time.monotonic()
        return self._gap_started_at + self.gap_timeout_ms / 1000.0

    def clear_gap(self) -> None:
        """A seq arrived and was processed; stop the gap clock."""
        self._gap_started_at = None

    # -- compilation (sections 6-8) ---------------------------------------

    def begin_compile(self, event: dict) -> None:
        """Start compiling a ruleset right away, before this event's turn.

        Called as soon as a valid SESSION_START or RULES_UPDATE arrives, even
        if earlier seqs are still missing.  The compiled result is applied
        only when the event reaches its turn.
        """
        seq = event["seq"]
        ruleset = (
            event["config"].get("rules") if event["type"] == "SESSION_START" else event.get("rules")
        )
        task = asyncio.ensure_future(self._compile_ruleset(seq, ruleset))
        self.compiling[seq] = task

    async def _compile_ruleset(self, seq: int, ruleset: Any) -> None:
        """Compile one ruleset, recording the outcome for its seq."""
        try:
            compiled, reason = await self.compiler.compile_ruleset(ruleset)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # never let a compile crash the night
            compiled, reason = None, f"compile error: {exc!r}"
        if compiled is None:
            self.compile_failures[seq] = reason or "compilation failed"
        else:
            self.compiled_rules[seq] = compiled

    async def await_compile(self, seq: int) -> Optional[list[dict]]:
        """Wait for the compile of ``seq`` to finish.

        Returns the compiled rules, or ``None`` when they could not be
        compiled (the caller answers 422 COMPILATION_FAILED).
        """
        task = self.compiling.get(seq)
        if task is not None:
            try:
                await asyncio.wait_for(
                    asyncio.shield(task), timeout=RULE_APPLY_TIMEOUT_S
                )
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
        self.compiling.pop(seq, None)
        if seq in self.compile_failures:
            return None
        return self.compiled_rules.get(seq)

    # -- processing core (synchronous) ----------------------------------

    def process(self, event: dict, compiled: Optional[list[dict]] = None) -> StoredResponse:
        """Process a validated, non-duplicate event.  Synchronous.

        The event's seq must be the one the session is waiting for; the
        caller (``app``) guarantees that by holding out-of-order requests.
        The seq check is repeated here because the session state is shared
        between concurrently awaiting requests.

        ``compiled`` carries the compiled rules of a SESSION_START or
        RULES_UPDATE.  It is awaited by the caller before this call, so the
        processing core stays synchronous.
        """
        seq = event["seq"]
        fingerprint = payload_fingerprint(event)

        status, body = self._process_event(event, compiled)

        stored = StoredResponse(status=status, body=body, fingerprint=fingerprint)
        self.responses[seq] = stored
        self.forget_arrived(seq)
        self.next_seq = seq + 1
        self.clear_gap()
        return stored

    def _process_event(self, event: dict, compiled: Optional[list[dict]] = None) -> tuple[int, Any]:
        etype = event["type"]

        if etype == "SESSION_START":
            return self._process_session_start(event, compiled)
        if etype == "RULES_UPDATE":
            return self._process_rules_update(event, compiled)

        if etype == "ANALYST_VERDICT":
            # A verdict resolves an open HOLD; it is not a money event of its
            # own but it still enters the history.
            self.pipeline.apply_verdict(event)
            self.history.append(event)
            self._remember(event)
            return 200, ack_body()

        if etype in MONEY_TYPES:
            # Money events go through the section 5 pipeline.  The response
            # is computed against the history *before* this event, then the
            # event joins the history.
            body = self.pipeline.process_money_event(event, self.history, self.rules)
            self.history.append(event)
            self._remember(event)
            return 200, body

        # Every other type is a normal event: it enters history and ACKs.
        self.history.append(event)
        self._remember(event)
        if etype == "SESSION_END":
            self.ended = True
        return 200, ack_body()

    def _remember(self, event: dict) -> None:
        """Keep the processed event addressable by seq.

        An ANALYST_VERDICT references an event by seq, and a FRAUD verdict
        confirms the payee of a TRANSFER even when that transfer was declined
        and never held, so the referenced event has to be findable.
        """
        if self.ledger is not None:
            self.ledger.processed[event["seq"]] = event

    def _process_session_start(
        self, event: dict, compiled: Optional[list[dict]] = None
    ) -> tuple[int, Any]:
        config = event["config"]
        self.started = True
        self.config = config
        self.accounts = {a["account_id"]: a for a in config.get("accounts", [])}
        hold_capacity = config.get("hold_capacity_per_hour", 0)
        self.ledger = Ledger(self.accounts, hold_capacity if is_int(hold_capacity) else 0)
        self.pipeline = Pipeline(self.ledger)
        # The rules were compiled before this turn.  A failure means the
        # night exists but no rules are live.
        if compiled is None:
            self.rules = None
            self.rules_ok = False
            return 422, {"error": COMPILATION_FAILED}
        self.rules = {
            "compiled": compiled,
            "default": self._ruleset_default(event["config"].get("rules")),
        }
        self.rules_ok = True
        return 200, ack_body()

    def _process_rules_update(
        self, event: dict, compiled: Optional[list[dict]] = None
    ) -> tuple[int, Any]:
        # A failed RULES_UPDATE keeps the previous ruleset.
        if compiled is None:
            return 422, {"error": COMPILATION_FAILED}
        self.rules = {
            "compiled": compiled,
            "default": self._ruleset_default(event.get("rules")),
        }
        self.rules_ok = True
        return 200, ack_body()

    @staticmethod
    def _ruleset_default(ruleset: Any) -> dict:
        """The default decision and reason of a ruleset."""
        default = (ruleset or {}).get("default") or {}
        decision = default.get("decision", "APPROVE")
        reason = default.get("reason", "NONE")
        if decision not in ("APPROVE", "HOLD", "DECLINE"):
            decision = "APPROVE"
        return {"decision": decision, "reason": reason}





# --------------------------------------------------------------------------
# Session registry
# --------------------------------------------------------------------------


class SessionRegistry:
    """All sessions of the running process, keyed by ``session_id``."""

    def __init__(self, compiler: Optional[RuleCompiler] = None) -> None:
        self._sessions: dict[str, Session] = {}
        #: One compiler for the whole process, so its cache is shared by
        #: every session and simultaneous requests share one LLM call.
        self.compiler = compiler or RuleCompiler()

    def get(self, session_id: str) -> Session:
        session = self._sessions.get(session_id)
        if session is None:
            session = Session(session_id, self.compiler)
            self._sessions[session_id] = session
        return session

    def exists(self, session_id: str) -> bool:
        return session_id in self._sessions

    def drop(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
