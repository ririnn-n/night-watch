"""Money ledger for Night Watch (SPEC.md sections 4 and 5).

Owns everything money-related for one night:

* account balances
* open holds
* ANALYST_VERDICT resolution (FRAUD credits back, LEGIT keeps the debit)
* frozen accounts
* the per-Dhaka-hour hold capacity counter

Balances are integers.

The HOLD model is the authoritative one from ``checker/oracle.py``: a HOLD
debits the sender straight away, so the money leaves the available balance
immediately.  A FRAUD verdict credits the money back and a LEGIT verdict
leaves the debit in place (the capture is the debit that already happened).
There is no separate reservation bucket: a single ledger keeps the two
interpretations from double-counting the same money.

Section 5 rules encoded here:

* money-in credits the amount even if the account is frozen
* a HOLD debits the amount (the available balance drops)
* an APPROVE debits the amount
* an approved INTERNAL transfer credits the receiver's A- account immediately
* a held INTERNAL transfer credits the receiver only on a later LEGIT verdict
* FRAUD on a TRANSFER marks the counterparty account as confirmed fraud forever
* a repeat verdict changes nothing
* hold capacity counts only FINAL holds, per Dhaka clock hour, and is never
  refunded in that hour even when the hold is later resolved
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from validation import is_int


# --------------------------------------------------------------------------
# Time helpers
# --------------------------------------------------------------------------


def dhaka_hour(ts: str) -> str:
    """The Dhaka clock-hour bucket key of a ts string.

    The spec's ts format carries an explicit ``+06:00`` offset, so the hour
    is read straight from the timestamp.  The bucket key is the local Dhaka
    date plus the hour, e.g. ``2026-12-10T23``.
    """
    return ts[:13]


def parse_ts(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z")


# --------------------------------------------------------------------------
# Holds
# --------------------------------------------------------------------------


@dataclass
class Hold:
    """One open HOLD.

    Attributes:
        seq: the seq of the money event that was held.
        account_id: the sender's account.
        amount: the held amount.
        event: the original money event (needed for the INTERNAL credit and
            for the counterparty fraud marking).
        ts: the held event's ts, used for the Dhaka-hour capacity bucket.
        resolved: ``None`` while open, otherwise ``"FRAUD"`` or ``"LEGIT"``.
    """

    seq: int
    account_id: str
    amount: int
    event: dict
    ts: str
    resolved: Optional[str] = None

    @property
    def is_open(self) -> bool:
        return self.resolved is None

    @property
    def counterparty_account(self) -> Optional[str]:
        if self.event.get("type") != "TRANSFER":
            return None
        counterparty = self.event.get("counterparty") or {}
        account_id = counterparty.get("account_id")
        return account_id if isinstance(account_id, str) else None


# --------------------------------------------------------------------------
# Ledger
# --------------------------------------------------------------------------


class Ledger:
    """Money state for one night."""

    def __init__(self, accounts: dict[str, dict], hold_capacity_per_hour: int = 0) -> None:
        #: account_id -> account record (carries the running balance).
        self.accounts = accounts
        self.hold_capacity_per_hour = hold_capacity_per_hour
        #: seq -> Hold
        self.holds: dict[int, Hold] = {}
        #: seq -> the processed event, so a verdict can find the event it
        #: references even when that event was declined (and never held).
        self.processed: dict[int, dict] = {}
        #: account ids frozen forever.
        self.frozen: set[str] = set()
        #: counterparty account ids confirmed fraud (forever).
        self.confirmed_fraud: set[str] = set()
        #: Dhaka hour bucket -> number of FINAL holds taken in that hour.
        self.hold_capacity_used: dict[str, int] = {}

    # -- balances --------------------------------------------------------

    def balance_of(self, account_id: str) -> int:
        """The raw stored balance of an account (0 when unknown)."""
        account = self.accounts.get(account_id)
        if account is None:
            return 0
        value = account.get("balance", 0)
        return value if is_int(value) else 0

    def available_balance(self, account_id: str) -> int:
        """Available balance: what the account may still spend.

        A HOLD debits the sender when it is opened, so held money is already
        gone from this number.
        """
        return self.balance_of(account_id)

    def debit(self, account_id: str, amount: int) -> None:
        """Take money out of an account (final debit)."""
        account = self.accounts.get(account_id)
        if account is not None:
            account["balance"] = self.balance_of(account_id) - amount

    def credit(self, account_id: str, amount: int) -> None:
        """Put money into an account."""
        account = self.accounts.get(account_id)
        if account is not None:
            account["balance"] = self.balance_of(account_id) + amount

    # -- freeze ----------------------------------------------------------

    def is_frozen(self, account_id: str) -> bool:
        return account_id in self.frozen

    def freeze(self, account_id: str) -> None:
        self.frozen.add(account_id)

    def is_confirmed_fraud(self, account_id: str) -> bool:
        return account_id in self.confirmed_fraud

    # -- hold capacity ---------------------------------------------------

    def hold_capacity_count(self, ts: str) -> int:
        """How many FINAL holds were taken in the event's Dhaka hour."""
        return self.hold_capacity_used.get(dhaka_hour(ts), 0)

    def hold_capacity_remaining(self, ts: str) -> int:
        return max(0, self.hold_capacity_per_hour - self.hold_capacity_used(ts))

    def hold_capacity_available(self, ts: str) -> bool:
        """True when a FINAL hold may still be taken in the event's hour."""
        return self.hold_capacity_count(ts) < self.hold_capacity_per_hour

    def consume_hold_capacity(self, ts: str) -> None:
        """Count one FINAL hold against the event's Dhaka hour.

        Never refunded in that hour, even when the hold is later resolved.
        """
        bucket = dhaka_hour(ts)
        self.hold_capacity_used[bucket] = self.hold_capacity_used.get(bucket, 0) + 1

    # -- holds -----------------------------------------------------------

    def open_hold(self, seq: int, account_id: str, amount: int, event: dict, ts: str) -> Hold:
        """Open a HOLD: take the money out of the sender's balance.

        The amount is debited right away, so the available balance drops by
        the held amount.  A FRAUD verdict gives the money back; a LEGIT
        verdict keeps it out (the capture is the debit that already
        happened).
        """
        hold = Hold(seq=seq, account_id=account_id, amount=amount, event=event, ts=ts)
        self.holds[seq] = hold
        self.debit(account_id, amount)
        self.consume_hold_capacity(ts)
        return hold

    def hold_for(self, seq: int) -> Optional[Hold]:
        return self.holds.get(seq)

    def open_hold_for(self, seq: int) -> Optional[Hold]:
        """The open (unresolved) hold for a seq, if any."""
        hold = self.holds.get(seq)
        if hold is not None and hold.is_open:
            return hold
        return None

    def release_hold(self, hold: Hold) -> None:
        """FRAUD: give the money back to the sender.

        The money was debited when the hold was opened, so it is credited
        back here.
        """
        if not hold.is_open:
            return
        hold.resolved = "FRAUD"
        self.credit(hold.account_id, hold.amount)

    def capture_hold(self, hold: Hold) -> None:
        """LEGIT: keep the debit that already happened.

        The money was debited when the hold was opened, so a capture only
        closes the hold: the money stays out of the sender.
        """
        if not hold.is_open:
            return
        hold.resolved = "LEGIT"

    def mark_counterparty_fraud(self, hold: Hold) -> None:
        """FRAUD on a TRANSFER marks the counterparty account as fraud."""
        counterparty = hold.counterparty_account
        if counterparty is not None:
            self.confirmed_fraud.add(counterparty)

    def mark_event_counterparty_fraud(self, event: Optional[dict]) -> None:
        """FRAUD on a TRANSFER marks the counterparty account as fraud.

        This works from the referenced event, not from a hold: a verdict on a
        transfer that was declined, or on a hold that was already resolved,
        still confirms the payee as a fraudster.
        """
        if not isinstance(event, dict):
            return
        if event.get("type") != "TRANSFER":
            return
        counterparty = event.get("counterparty") or {}
        account_id = counterparty.get("account_id")
        if isinstance(account_id, str):
            self.confirmed_fraud.add(account_id)

    def apply_verdict(self, seq: int, verdict: str) -> Optional[dict]:
        """Apply an ANALYST_VERDICT to the hold on ``seq``.

        Returns a dict describing the effect, or ``None`` when the verdict
        has no effect (no hold, already resolved, or not a hold).  A repeat
        verdict changes nothing.
        """
        # The payee is confirmed as a fraudster whenever a FRAUD verdict
        # references a TRANSFER, even when there is no open hold for it.
        if verdict == "FRAUD":
            hold = self.holds.get(seq)
            referenced = hold.event if hold is not None else self.processed.get(seq)
            self.mark_event_counterparty_fraud(referenced)

        hold = self.holds.get(seq)
        if hold is None or not hold.is_open:
            return None

        if verdict == "FRAUD":
            self.release_hold(hold)
            return {
                "action": "released",
                "account_id": hold.account_id,
                "amount": hold.amount,
                "credited_receiver": None,
            }

        # LEGIT: capture the reservation and credit the receiver when the
        # held transfer was INTERNAL.
        self.capture_hold(hold)
        credited = None
        counterparty = hold.counterparty_account
        if hold.event.get("type") == "TRANSFER" and hold.event.get("rail") == "INTERNAL":
            if counterparty is not None:
                self.credit(counterparty, hold.amount)
                credited = counterparty
        return {
            "action": "captured",
            "account_id": hold.account_id,
            "amount": hold.amount,
            "credited_receiver": credited,
        }

    def credit_internal_receiver(self, event: dict) -> Optional[str]:
        """Credit the receiver of an approved INTERNAL transfer."""
        if event.get("type") != "TRANSFER" or event.get("rail") != "INTERNAL":
            return None
        counterparty = event.get("counterparty") or {}
        receiver = counterparty.get("account_id")
        if not isinstance(receiver, str):
            return None
        amount = event.get("amount")
        if not is_int(amount):
            return None
        self.credit(receiver, amount)
        return receiver
