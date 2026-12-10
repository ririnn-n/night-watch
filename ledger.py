"""Money ledger for Night Watch (SPEC.md sections 4 and 5).

Owns everything money-related for one night:

* available balances (a HOLD reserves money by lowering the available balance)
* open holds and the reservation each one holds
* ANALYST_VERDICT resolution (FRAUD releases, LEGIT captures)
* frozen accounts
* the per-Dhaka-hour hold capacity counter

Balances are integers.  A reservation is tracked separately from the balance so
that releasing a hold (FRAUD verdict) can restore the money exactly.

Section 5 rules encoded here:

* money-in credits the amount even if the account is frozen
* a HOLD reserves the amount (available balance drops)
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
        amount: the reserved amount.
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
        #: account_id -> reserved amount (sum of open holds).
        self.reserved: dict[str, int] = {}
        #: seq -> Hold
        self.holds: dict[int, Hold] = {}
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

    def reserved_of(self, account_id: str) -> int:
        return self.reserved.get(account_id, 0)

    def available_balance(self, account_id: str) -> int:
        """Available balance: the stored balance minus open reservations."""
        return self.balance_of(account_id) - self.reserved_of(account_id)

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
        """Open a HOLD: reserve the money and count it against the hour.

        Nothing is settled yet.  The amount is recorded as reserved, so the
        available balance (balance minus reservations) drops by the held
        amount.  A LEGIT verdict turns the reservation into a final debit;
        a FRAUD verdict drops it and the money stays available.
        """
        hold = Hold(seq=seq, account_id=account_id, amount=amount, event=event, ts=ts)
        self.holds[seq] = hold
        self.reserved[account_id] = self.reserved.get(account_id, 0) + amount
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
        """FRAUD: release the reservation back to the sender.

        The money was only reserved (never debited), so dropping the
        reservation returns it to the available balance.
        """
        if not hold.is_open:
            return
        hold.resolved = "FRAUD"
        self.reserved[hold.account_id] = max(
            0, self.reserved.get(hold.account_id, 0) - hold.amount
        )

    def capture_hold(self, hold: Hold) -> None:
        """LEGIT: capture the reservation into a final debit.

        The money leaves the settled balance and the reservation is dropped,
        so the available balance stays where the HOLD left it.
        """
        if not hold.is_open:
            return
        hold.resolved = "LEGIT"
        self.reserved[hold.account_id] = max(
            0, self.reserved.get(hold.account_id, 0) - hold.amount
        )
        self.debit(hold.account_id, hold.amount)

    def mark_counterparty_fraud(self, hold: Hold) -> None:
        """FRAUD on a TRANSFER marks the counterparty account as fraud."""
        counterparty = hold.counterparty_account
        if counterparty is not None:
            self.confirmed_fraud.add(counterparty)

    def apply_verdict(self, seq: int, verdict: str) -> Optional[dict]:
        """Apply an ANALYST_VERDICT to the hold on ``seq``.

        Returns a dict describing the effect, or ``None`` when the verdict
        has no effect (no hold, already resolved, or not a hold).  A repeat
        verdict changes nothing.
        """
        hold = self.holds.get(seq)
        if hold is None or not hold.is_open:
            return None

        if verdict == "FRAUD":
            self.release_hold(hold)
            self.mark_counterparty_fraud(hold)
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
