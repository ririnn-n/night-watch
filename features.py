"""Facts and features for Night Watch (SPEC.md sections 6 and 7).

Two kinds of fact:

1. ``event.<dotted.path>`` -- any field of the current event.
2. Built-ins and ``f.*`` features computed from the night's history.

The history is the list of every valid, non-duplicate event ALREADY PROCESSED
this night, in seq order, whatever its decision (declined, frozen,
insufficient-funds included).  Lost / invalid / duplicate / given-up events
are not in it.  Features see events from before a RULES_UPDATE too.

Window semantics: "W minutes before" means past event ts in ``[t-W, t]``
inclusive of both ends, where ``t`` is the current event's ts.  "mins since"
is floor of whole minutes.

Key semantics: a past event counts only if it matches the current event on
the feature's key.  If the CURRENT event has no value for that key, the
feature is MISSING (null).  A past event lacking the key never counts.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Callable, Optional

from validation import MONEY_OUT_TYPES, is_int

OUT_TYPES = set(MONEY_OUT_TYPES)

#: The money-out types ("OUT" in the keyword table).
OUT = OUT_TYPES

#: Windows (in minutes) defined for the ``f.failed_logins_{N}m`` family.
FAILED_LOGIN_WINDOWS = (20, 30, 45, 60)

#: Windows (in minutes) defined for the ``f.out_count_{N}m`` family.
OUT_COUNT_WINDOWS = (10, 15, 20, 25, 30)

#: Windows (in minutes) defined for the ``f.out_sum_{N}m`` family.
OUT_SUM_WINDOWS = (15, 30, 60, 90)

#: Windows (in minutes) defined for the card-count family.
CARD_COUNT_WINDOWS = (5, 10, 15, 30)

_MISSING = object()


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------


def parse_ts(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z")


def parse_date(value: Any) -> Optional[date]:
    """Parse a YYYY-MM-DD date string; ``None`` when null."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def get_path(event: dict, path: str) -> Any:
    """Read a dotted path out of the event.

    Absent or null -> missing.  An empty string is a present value.
    """
    current: Any = event
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return _MISSING
        current = current[part]
    if current is None:
        return _MISSING
    return current


def customer_id_of(event: dict) -> Optional[str]:
    customer = event.get("customer")
    if not isinstance(customer, dict):
        return None
    value = customer.get("id")
    return value if isinstance(value, str) else None


def account_id_of(event: dict) -> Optional[str]:
    value = event.get("account_id")
    return value if isinstance(value, str) else None


def device_id_of(event: dict) -> Optional[str]:
    value = event.get("device_id")
    return value if isinstance(value, str) else None


def card_id_of(event: dict) -> Optional[str]:
    value = event.get("card_id")
    return value if isinstance(value, str) else None


def agent_id_of(event: dict) -> Optional[str]:
    value = event.get("agent_id")
    return value if isinstance(value, str) else None


def counterparty_account_of(event: dict) -> Optional[str]:
    counterparty = event.get("counterparty")
    if not isinstance(counterparty, dict):
        return None
    value = counterparty.get("account_id")
    return value if isinstance(value, str) else None


def amount_of(event: dict) -> Optional[int]:
    value = event.get("amount")
    return value if is_int(value) else None


# --------------------------------------------------------------------------
# Feature definitions
# --------------------------------------------------------------------------


class Feature:
    """Base class for a feature computation.

    A feature is identified by its name (e.g. ``f.out_count_10m``) and knows
    how to compute itself from the current event and the history.
    """

    name = ""

    def compute(self, current: dict, history: list[dict]) -> Any:
        """Return the feature value, or ``None`` when it is missing."""
        raise NotImplementedError

    # -- shared helpers ---------------------------------------------------

    @staticmethod
    def in_window(event: dict, current_ts: datetime, minutes: int) -> bool:
        """True when ``event``'s ts is within [t-W, t] inclusive both ends."""
        try:
            ts = parse_ts(event["ts"])
        except (KeyError, TypeError, ValueError):
            return False
        delta = (current_ts - ts).total_seconds() / 60.0
        return -1e-9 <= delta <= minutes + 1e-9

    @staticmethod
    def key_matches(event: dict, current: dict, key: str) -> bool:
        """True when the past event matches the current event on ``key``.

        The current event must have a value for the key, and the past event
        must have the same value.
        """
        getters = {
            "account_id": account_id_of,
            "customer.id": customer_id_of,
            "card_id": card_id_of,
            "device_id": device_id_of,
            "counterparty.account_id": counterparty_account_of,
            "agent_id": agent_id_of,
        }
        getter = getters.get(key)
        if getter is None:
            return False
        current_value = getter(current)
        if current_value is None:
            return False
        return getter(event) == current_value

    @staticmethod
    def current_has_key(current: dict, key: str) -> bool:
        """True when the current event carries a value for ``key``.

        When it does not, the feature is MISSING (null).
        """
        getters = {
            "account_id": account_id_of,
            "customer.id": customer_id_of,
            "card_id": card_id_of,
            "device_id": device_id_of,
            "counterparty.account_id": counterparty_account_of,
            "agent_id": agent_id_of,
        }
        getter = getters.get(key)
        if getter is None:
            return False
        return getter(current) is not None

    def matching(
        self,
        current: dict,
        history: list[dict],
        types: tuple[str, ...],
        minutes: int,
        key: str,
        include_current: bool,
    ) -> list[dict]:
        """Past events of the given types, in window, matching the key.

        ``include_current`` says whether the current event itself counts
        (only where the keyword table says so, and only when it qualifies
        for the type and any extra filter).
        """
        current_ts = parse_ts(current["ts"])
        out: list[dict] = []
        for event in history:
            if event.get("type") not in types:
                continue
            if not self.in_window(event, current_ts, minutes):
                continue
            if not self.key_matches(event, current, key):
                continue
            out.append(event)
        if include_current and current.get("type") in types:
            if self.key_matches(current, current, key):
                out.insert(0, current)
        return out


class CountFeature(Feature):
    """Counts matching past events."""

    def __init__(
        self,
        name: str,
        types: tuple[str, ...],
        minutes: int,
        key: str,
        include_current: bool = False,
        distinct_field: Optional[str] = None,
        predicate: Optional[Callable[[dict], bool]] = None,
        empty_is_zero: bool = True,
    ) -> None:
        self.name = name
        self.types = types
        self.minutes = minutes
        self.key = key
        self.include_current = include_current
        self.distinct_field = distinct_field
        self.predicate = predicate
        self.empty_is_zero = empty_is_zero

    def compute(self, current: dict, history: list[dict]) -> Any:
        if not self.current_has_key(current, self.key):
            return None
        events = self.matching(
            current, history, self.types, self.minutes, self.key, self.include_current
        )
        if self.predicate is not None:
            events = [e for e in events if self.predicate(e)]
        if self.distinct_field is not None:
            values = set()
            for event in events:
                getter = {
                    "agent_id": agent_id_of,
                    "account_id": account_id_of,
                    "customer.id": customer_id_of,
                    "device_id": device_id_of,
                    "counterparty.account_id": counterparty_account_of,
                }.get(self.distinct_field)
                value = getter(event) if getter else None
                if value is not None:
                    values.add(value)
            count = len(values)
        else:
            count = len(events)
        if count == 0 and not self.empty_is_zero:
            return None
        return count


class SumFeature(Feature):
    """Sums the amounts of matching past events."""

    def __init__(
        self,
        name: str,
        types: tuple[str, ...],
        minutes: int,
        key: str,
        include_current: bool = False,
        predicate: Optional[Callable[[dict], bool]] = None,
        skip_missing_amount: bool = True,
        empty_is_zero: bool = True,
    ) -> None:
        self.name = name
        self.types = types
        self.minutes = minutes
        self.key = key
        self.include_current = include_current
        self.predicate = predicate
        self.skip_missing_amount = skip_missing_amount
        self.empty_is_zero = empty_is_zero

    def compute(self, current: dict, history: list[dict]) -> Any:
        if not self.current_has_key(current, self.key):
            return None
        events = self.matching(
            current, history, self.types, self.minutes, self.key, self.include_current
        )
        if self.predicate is not None:
            events = [e for e in events if self.predicate(e)]
        total = 0
        seen = False
        for event in events:
            amount = amount_of(event)
            if amount is None:
                if self.skip_missing_amount:
                    continue
                return None
            total += amount
            seen = True
        if not seen and not self.empty_is_zero:
            return None
        return total


class MaxFeature(Feature):
    """Maximum amount over matching past events."""

    def __init__(
        self,
        name: str,
        types: tuple[str, ...],
        minutes: int,
        key: str,
        include_current: bool = False,
    ) -> None:
        self.name = name
        self.types = types
        self.minutes = minutes
        self.key = key
        self.include_current = include_current

    def compute(self, current: dict, history: list[dict]) -> Any:
        if not self.current_has_key(current, self.key):
            return None
        events = self.matching(
            current, history, self.types, self.minutes, self.key, self.include_current
        )
        amounts = [a for a in (amount_of(e) for e in events) if a is not None]
        if not amounts:
            return None
        return max(amounts)


class LastValueFeature(Feature):
    """Value carried by the latest earlier matching event.

    ``field`` is the event field to read.  The feature is missing when there
    is no earlier matching event, or when that event has no such field (or
    has it null).
    """

    def __init__(
        self,
        name: str,
        types: tuple[str, ...],
        key: str,
        field: str,
        minutes: Optional[int] = None,
    ) -> None:
        self.name = name
        self.types = types
        self.key = key
        self.field = field
        self.minutes = minutes

    def compute(self, current: dict, history: list[dict]) -> Any:
        if not self.current_has_key(current, self.key):
            return None
        current_ts = parse_ts(current["ts"])
        latest: Optional[dict] = None
        for event in history:
            if event.get("type") not in self.types:
                continue
            if self.minutes is not None and not self.in_window(event, current_ts, self.minutes):
                continue
            if not self.key_matches(event, current, self.key):
                continue
            # The history is in seq order; the last match is the latest.
            latest = event
        if latest is None:
            return None
        if self.field not in latest or latest[self.field] is None:
            return None
        return latest[self.field]


class MinutesSinceFeature(Feature):
    """Whole minutes since the latest earlier matching event."""

    def __init__(self, name: str, types: tuple[str, ...], key: str, predicate=None) -> None:
        self.name = name
        self.types = types
        self.key = key
        self.predicate = predicate

    def compute(self, current: dict, history: list[dict]) -> Any:
        if not self.current_has_key(current, self.key):
            return None
        current_ts = parse_ts(current["ts"])
        latest: Optional[dict] = None
        for event in history:
            if event.get("type") not in self.types:
                continue
            if self.predicate is not None and not self.predicate(event):
                continue
            if not self.key_matches(event, current, self.key):
                continue
            latest = event
        if latest is None:
            return None
        try:
            ts = parse_ts(latest["ts"])
        except (KeyError, TypeError, ValueError):
            return None
        return int((current_ts - ts).total_seconds() // 60)


# --------------------------------------------------------------------------
# The feature registry
# --------------------------------------------------------------------------


def _build_features() -> dict[str, Feature]:
    features: list[Feature] = []

    # -- MFS cash-out / agent features -----------------------------------
    features.append(
        CountFeature(
            "f.agents_90m",
            ("MFS_CASHOUT",),
            90,
            "account_id",
            include_current=True,
            distinct_field="agent_id",
        )
    )
    features.append(
        CountFeature("f.bills_20m", ("BILL_PAY",), 20, "account_id", include_current=False)
    )

    # -- card features ---------------------------------------------------
    features.append(
        CountFeature("f.card_30m", ("CARD_TXN",), 30, "card_id", include_current=False)
    )
    features.append(
        CountFeature("f.card_cnt_5m", ("CARD_TXN",), 5, "card_id", include_current=False)
    )
    features.append(
        CountFeature("f.card_count_10m", ("CARD_TXN",), 10, "card_id", include_current=False)
    )
    features.append(
        CountFeature("f.card_txn_15m", ("CARD_TXN",), 15, "card_id", include_current=False)
    )
    features.append(
        MaxFeature("f.card_max_120m", ("CARD_TXN",), 120, "card_id", include_current=True)
    )
    features.append(
        MaxFeature("f.card_max_30m", ("CARD_TXN",), 30, "card_id", include_current=False)
    )
    features.append(
        CountFeature(
            "f.small_card_10m",
            ("CARD_TXN",),
            10,
            "card_id",
            include_current=False,
            predicate=lambda e: (amount_of(e) is not None and amount_of(e) <= 100),
        )
    )

    # -- cash-out features -----------------------------------------------
    features.append(
        CountFeature("f.cash_count_60m", ("MFS_CASHOUT",), 60, "customer.id", include_current=False)
    )
    features.append(
        MaxFeature("f.cash_max_45m", ("MFS_CASHOUT",), 45, "account_id", include_current=False)
    )
    features.append(
        CountFeature("f.cashouts_10m", ("MFS_CASHOUT",), 10, "account_id", include_current=False)
    )

    # -- counterparty sender features ------------------------------------
    features.append(
        CountFeature(
            "f.cp_senders_30m",
            ("TRANSFER",),
            30,
            "counterparty.account_id",
            include_current=True,
            distinct_field="account_id",
        )
    )
    features.append(
        CountFeature(
            "f.payers_60m",
            ("TRANSFER",),
            60,
            "counterparty.account_id",
            include_current=False,
            distinct_field="account_id",
        )
    )
    features.append(
        CountFeature(
            "f.senders_15m",
            ("TRANSFER",),
            15,
            "counterparty.account_id",
            include_current=True,
            distinct_field="account_id",
        )
    )
    features.append(
        CountFeature(
            "f.senders_to_cp_60m",
            ("TRANSFER",),
            60,
            "counterparty.account_id",
            include_current=True,
            distinct_field="account_id",
        )
    )

    # -- customer amount feature -----------------------------------------
    features.append(
        SumFeature(
            "f.cust_amt_60m",
            ("TRANSFER", "LOGIN"),
            60,
            "customer.id",
            include_current=False,
        )
    )

    # -- device features -------------------------------------------------
    features.append(
        CountFeature(
            "f.dev_big_60m",
            ("TRANSFER", "MFS_CASHOUT"),
            60,
            "device_id",
            include_current=False,
            predicate=lambda e: (amount_of(e) is not None and amount_of(e) >= 10000),
        )
    )
    features.append(
        CountFeature(
            "f.dev_fail_30m",
            ("LOGIN",),
            30,
            "device_id",
            include_current=False,
            predicate=lambda e: e.get("success") is False,
        )
    )
    features.append(
        CountFeature(
            "f.dev_people_60m",
            ("LOGIN", "TRANSFER"),
            60,
            "device_id",
            include_current=False,
            distinct_field="customer.id",
        )
    )
    features.append(
        CountFeature(
            "f.devices_60m",
            ("LOGIN",),
            60,
            "customer.id",
            include_current=False,
            distinct_field="device_id",
        )
    )

    # -- failed login features -------------------------------------------
    features.append(
        CountFeature(
            "f.failed_25m",
            ("LOGIN",),
            25,
            "customer.id",
            include_current=False,
            predicate=lambda e: e.get("success") is False,
        )
    )
    for window in FAILED_LOGIN_WINDOWS:
        features.append(
            CountFeature(
                f"f.failed_logins_{window}m",
                ("LOGIN",),
                window,
                "customer.id",
                include_current=False,
                predicate=lambda e: e.get("success") is False,
            )
        )

    # -- last-* features -------------------------------------------------
    features.append(
        LastValueFeature("f.last_memo", ("TRANSFER",), "account_id", "memo")
    )
    features.append(
        LastValueFeature("f.last_out_memo", ("TRANSFER", "MFS_CASHOUT"), "account_id", "memo")
    )
    features.append(
        LastValueFeature(
            "f.last_reset_method", ("PASSWORD_RESET",), "customer.id", "method"
        )
    )

    # -- mins-since features ---------------------------------------------
    features.append(
        MinutesSinceFeature("f.mins_since_device_change", ("DEVICE_CHANGE",), "customer.id")
    )
    features.append(
        MinutesSinceFeature(
            "f.mins_since_fail",
            ("LOGIN",),
            "customer.id",
            predicate=lambda e: e.get("success") is False,
        )
    )
    features.append(
        MinutesSinceFeature(
            "f.mins_since_login",
            ("LOGIN",),
            "customer.id",
            predicate=lambda e: e.get("success") is True,
        )
    )
    features.append(
        MinutesSinceFeature("f.mins_since_out", tuple(sorted(OUT_TYPES)), "account_id")
    )
    features.append(
        MinutesSinceFeature("f.mins_since_reset", ("PASSWORD_RESET",), "customer.id")
    )
    features.append(
        MinutesSinceFeature("f.mins_since_sim_swap", ("SIM_SWAP",), "customer.id")
    )

    # -- new device ------------------------------------------------------
    features.append(
        LastValueFeature(
            "f.new_device", ("DEVICE_CHANGE",), "customer.id", "new_device_id"
        )
    )

    # -- outgoing counts -------------------------------------------------
    features.append(
        CountFeature("f.out_cnt_60m", tuple(sorted(OUT_TYPES)), 60, "account_id")
    )
    for window in OUT_COUNT_WINDOWS:
        features.append(
            CountFeature(
                f"f.out_count_{window}m", tuple(sorted(OUT_TYPES)), window, "account_id"
            )
        )

    # -- outgoing sums ---------------------------------------------------
    features.append(
        SumFeature(
            "f.out_new_sum_90m",
            ("TRANSFER",),
            90,
            "account_id",
            include_current=False,
            predicate=lambda e: _first_seen_missing(e),
        )
    )
    features.append(
        SumFeature(
            "f.out_sum_30m_inc",
            tuple(sorted(OUT_TYPES)),
            30,
            "account_id",
            include_current=True,
        )
    )
    for window in OUT_SUM_WINDOWS:
        features.append(
            SumFeature(
                f"f.out_sum_{window}m", tuple(sorted(OUT_TYPES)), window, "account_id"
            )
        )

    # -- transfer max ----------------------------------------------------
    features.append(
        MaxFeature("f.tr_max_60m", ("TRANSFER",), 60, "account_id", include_current=False)
    )

    return {feature.name: feature for feature in features}


def _first_seen_missing(event: dict) -> bool:
    """True when the event is a TRANSFER whose counterparty.first_seen is
    missing or null."""
    counterparty = event.get("counterparty")
    if not isinstance(counterparty, dict):
        return True
    return counterparty.get("first_seen") is None


FEATURES: dict[str, Feature] = _build_features()


# --------------------------------------------------------------------------
# Built-in facts
# --------------------------------------------------------------------------


def built_in_facts(current: dict, available_balance: int) -> dict[str, Any]:
    """Compute the built-in facts of section 6 for the current event.

    Returns a dict of fact name -> value.  Facts that do not apply to this
    event kind are omitted (they are TRANSFER-only, or need a geo field).

    * ``account.balance``            available balance just before this event
    * ``txn.hour``                   Dhaka hour 0-23
    * ``txn.geo_is_home``            geo == customer.home_geo
    * ``txn.amount_pct_of_monthly_avg``
    * ``counterparty.is_new``
    * ``counterparty.first_seen_days``
    * ``counterparty.confirmed_fraud``
    * ``counterparty.mins_since_beneficiary_add``
    """
    facts: dict[str, Any] = {}

    facts["account.balance"] = available_balance

    # txn.hour -- the ts carries an explicit +06:00 offset.
    try:
        ts = parse_ts(current["ts"])
        facts["txn.hour"] = ts.hour
    except (KeyError, TypeError, ValueError):
        facts["txn.hour"] = None

    # txn.geo_is_home -- only events that carry a geo.
    geo = current.get("geo")
    customer = current.get("customer")
    home_geo = customer.get("home_geo") if isinstance(customer, dict) else None
    if isinstance(geo, str) and isinstance(home_geo, str):
        facts["txn.geo_is_home"] = geo == home_geo
    else:
        facts["txn.geo_is_home"] = None

    # txn.amount_pct_of_monthly_avg
    amount = amount_of(current)
    avg = customer.get("avg_monthly_out") if isinstance(customer, dict) else None
    if amount is not None and is_int(avg):
        facts["txn.amount_pct_of_monthly_avg"] = (amount * 100) // max(1, avg)
    else:
        facts["txn.amount_pct_of_monthly_avg"] = None

    # TRANSFER-only counterparty facts.
    if current.get("type") == "TRANSFER":
        counterparty = current.get("counterparty")
        counterparty = counterparty if isinstance(counterparty, dict) else {}

        first_seen = counterparty.get("first_seen")
        facts["counterparty.is_new"] = first_seen is None

        first_seen_date = parse_date(first_seen)
        if first_seen_date is None:
            facts["counterparty.first_seen_days"] = None
        else:
            try:
                event_date = parse_ts(current["ts"]).date()
                facts["counterparty.first_seen_days"] = (event_date - first_seen_date).days
            except (KeyError, TypeError, ValueError):
                facts["counterparty.first_seen_days"] = None

    return facts


# --------------------------------------------------------------------------
# The fact reader used by the rule engine
# --------------------------------------------------------------------------


def compute_facts(
    current: dict,
    history: list[dict],
    names: list[str],
    available_balance: int,
    confirmed_fraud: Optional[set[str]] = None,
) -> dict[str, Any]:
    """Compute the requested fact names for the current event.

    ``names`` is the set of fact names read by any ENABLED rule of the live
    ruleset.  Facts not in the keyword table evaluate as missing (null).
    ``event.*`` paths are read straight from the current event.
    """
    facts: dict[str, Any] = {}
    confirmed_fraud = confirmed_fraud or set()

    for name in names:
        if name.startswith("event."):
            value = get_path(current, name[len("event.") :])
            facts[name] = None if value is _MISSING else value
            continue

        feature = FEATURES.get(name)
        if feature is not None:
            facts[name] = feature.compute(current, history)
            continue

        if name in (
            "account.balance",
            "txn.hour",
            "txn.geo_is_home",
            "txn.amount_pct_of_monthly_avg",
            "counterparty.is_new",
            "counterparty.first_seen_days",
        ):
            built = built_in_facts(current, available_balance)
            facts[name] = built.get(name)
            continue

        if name == "counterparty.confirmed_fraud":
            counterparty = current.get("counterparty")
            account_id = (
                counterparty.get("account_id") if isinstance(counterparty, dict) else None
            )
            if isinstance(account_id, str):
                facts[name] = account_id in confirmed_fraud
            else:
                facts[name] = None
            continue

        if name == "counterparty.mins_since_beneficiary_add":
            facts[name] = _mins_since_beneficiary_add(current, history)
            continue

        # Not in the keyword table: MISSING.  Never computed.
        facts[name] = None

    return facts


def _mins_since_beneficiary_add(current: dict, history: list[dict]) -> Optional[int]:
    """Floor minutes since this customer's latest BENEFICIARY_ADD that added
    the current event's counterparty account."""
    counterparty = current.get("counterparty")
    if not isinstance(counterparty, dict):
        return None
    target = counterparty.get("account_id")
    if not isinstance(target, str):
        return None

    customer_id = customer_id_of(current)
    if customer_id is None:
        return None

    latest: Optional[dict] = None
    for event in history:
        if event.get("type") != "BENEFICIARY_ADD":
            continue
        if customer_id_of(event) != customer_id:
            continue
        beneficiary = event.get("beneficiary")
        if not isinstance(beneficiary, dict):
            continue
        if beneficiary.get("account_id") != target:
            continue
        latest = event
    if latest is None:
        return None
    try:
        current_ts = parse_ts(current["ts"])
        latest_ts = parse_ts(latest["ts"])
    except (KeyError, TypeError, ValueError):
        return None
    return int((current_ts - latest_ts).total_seconds() // 60)
