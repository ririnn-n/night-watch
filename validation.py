"""Event validation for Night Watch (SPEC.md sections 1 and 2).

Pure, synchronous and side-effect free: every function here only inspects the
event payload.  A validation failure never touches session state.

Error codes (section 2):
    MALFORMED_JSON, MISSING_FIELD, INVALID_FIELD, UNKNOWN_TYPE,
    UNKNOWN_SESSION, UNKNOWN_ACCOUNT
and the 409/422 codes raised by the session layer:
    PAYLOAD_MISMATCH, STALE_SEQ, COMPILATION_FAILED
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

# --------------------------------------------------------------------------
# Error codes
# --------------------------------------------------------------------------

MALFORMED_JSON = "MALFORMED_JSON"
MISSING_FIELD = "MISSING_FIELD"
INVALID_FIELD = "INVALID_FIELD"
UNKNOWN_TYPE = "UNKNOWN_TYPE"
UNKNOWN_SESSION = "UNKNOWN_SESSION"
UNKNOWN_ACCOUNT = "UNKNOWN_ACCOUNT"
PAYLOAD_MISMATCH = "PAYLOAD_MISMATCH"
STALE_SEQ = "STALE_SEQ"
COMPILATION_FAILED = "COMPILATION_FAILED"

# Status codes used by the HTTP layer for each error code.
HTTP_STATUS = {
    MALFORMED_JSON: 400,
    MISSING_FIELD: 400,
    INVALID_FIELD: 400,
    UNKNOWN_TYPE: 400,
    UNKNOWN_SESSION: 400,
    UNKNOWN_ACCOUNT: 400,
    PAYLOAD_MISMATCH: 409,
    STALE_SEQ: 409,
    COMPILATION_FAILED: 422,
}

# --------------------------------------------------------------------------
# Enumerations from the spec
# --------------------------------------------------------------------------

RAILS = ("NPSB", "BEFTN", "RTGS", "INTERNAL")
SEGMENTS = ("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL")
AGE_BANDS = ("18-25", "26-35", "36-45", "46-59", "60+")
VERDICTS = ("FRAUD", "LEGIT")
ENTRY_MODES = ("ONLINE", "POS")
DECISIONS = ("APPROVE", "HOLD", "DECLINE")

MONEY_OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MONEY_IN_TYPES = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY_TYPES = MONEY_OUT_TYPES + MONEY_IN_TYPES
OUT_TYPES = MONEY_OUT_TYPES  # the "OUT" set used by the feature table

ALL_TYPES = (
    "SESSION_START",
    "RULES_UPDATE",
    "SESSION_END",
    "LOGIN",
    "DEVICE_CHANGE",
    "SIM_SWAP",
    "PASSWORD_RESET",
    "BENEFICIARY_ADD",
    "ANALYST_VERDICT",
    "TRANSFER",
    "MFS_CASHOUT",
    "CARD_TXN",
    "BILL_PAY",
    "SALARY_CREDIT",
    "REMITTANCE_IN",
)

# ts format is exactly YYYY-MM-DDTHH:MM:SS+06:00
TS_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

#: Dhaka clock is a fixed +06:00 offset for the whole spec.
DHAKA = timezone(timedelta(hours=6))

# --------------------------------------------------------------------------
# Field tables
# --------------------------------------------------------------------------

#: Top-level required fields per event type.  ``customer`` carries the whole
#: customer block (id, segment, age_band, account_age_days, last_active_days,
#: avg_monthly_out, home_geo).
REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "SESSION_START": ("config",),
    "RULES_UPDATE": ("rules",),
    "SESSION_END": (),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "SIM_SWAP": ("customer",),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "TRANSFER": (
        "customer",
        "account_id",
        "amount",
        "rail",
        "device_id",
        "geo",
        "counterparty",
    ),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
}

#: Required sub-fields of the customer block.
CUSTOMER_FIELDS = (
    "id",
    "segment",
    "age_band",
    "account_age_days",
    "last_active_days",
    "avg_monthly_out",
    "home_geo",
)

#: Required sub-fields of nested blocks.
COUNTERPARTY_FIELDS = ("account_id", "bank", "name", "first_seen")
BENEFICIARY_FIELDS = ("account_id", "bank", "name")
MERCHANT_FIELDS = ("id", "category", "country")
CONFIG_FIELDS = (
    "night_start",
    "night_end",
    "hold_capacity_per_hour",
    "gap_timeout_ms",
    "accounts",
    "rules",
)
ACCOUNT_FIELDS = ("account_id", "customer_id", "balance")


class ValidationError(Exception):
    """Raised when an event is rejected.  ``code`` is one of the spec codes."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


# --------------------------------------------------------------------------
# Primitive helpers
# --------------------------------------------------------------------------


def is_int(value: Any) -> bool:
    """True for a genuine integer.  ``bool`` is explicitly NOT an int here."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_positive_int(value: Any) -> bool:
    return is_int(value) and value > 0


def is_str(value: Any) -> bool:
    return isinstance(value, str)


def parse_ts(value: Any) -> datetime:
    """Parse the strict ts format.  Raises ValidationError(INVALID_FIELD)."""
    if not is_str(value) or not TS_PATTERN.match(value):
        raise ValidationError(INVALID_FIELD, f"malformed ts {value!r}")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError as exc:  # e.g. 2026-13-45T...
        raise ValidationError(INVALID_FIELD, f"malformed ts {value!r}: {exc}") from exc


def parse_date(value: Any) -> Optional[datetime]:
    """Parse a YYYY-MM-DD date.  Returns None when the value is null/None."""
    if value is None:
        return None
    if not is_str(value) or not DATE_PATTERN.match(value):
        raise ValidationError(INVALID_FIELD, f"malformed date {value!r}")
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValidationError(INVALID_FIELD, f"malformed date {value!r}: {exc}") from exc


def _require(event: dict, name: str) -> Any:
    """Fetch a required field.  Absent or null -> MISSING_FIELD."""
    if name not in event or event[name] is None:
        raise ValidationError(MISSING_FIELD, f"missing {name}")
    return event[name]


# --------------------------------------------------------------------------
# Envelope validation
# --------------------------------------------------------------------------


def validate_envelope(event: Any) -> dict:
    """Validate the common envelope.  Returns the event as a dict."""
    if not isinstance(event, dict):
        raise ValidationError(MALFORMED_JSON, "event is not a JSON object")

    session_id = _require(event, "session_id")
    if not is_str(session_id) or not session_id:
        raise ValidationError(INVALID_FIELD, "session_id must be a non-empty string")

    seq = _require(event, "seq")
    if not is_positive_int(seq):
        raise ValidationError(INVALID_FIELD, "seq must be a positive integer")

    etype = _require(event, "type")
    if not is_str(etype):
        raise ValidationError(INVALID_FIELD, "type must be a string")
    if etype not in ALL_TYPES:
        raise ValidationError(UNKNOWN_TYPE, f"unknown type {etype!r}")

    ts = _require(event, "ts")
    parse_ts(ts)

    # received_at is part of the envelope and is NEVER used by the service,
    # but it must still be a well-formed timestamp: a missing one is a
    # missing envelope field and a malformed one is an invalid field.  It
    # must not corrupt the payload comparison either.
    received_at = _require(event, "received_at")
    parse_ts(received_at)
    return event


# --------------------------------------------------------------------------
# Customer block
# --------------------------------------------------------------------------


def validate_customer(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise ValidationError(INVALID_FIELD, "customer must be an object")

    for name in CUSTOMER_FIELDS:
        if name not in raw or raw[name] is None:
            raise ValidationError(MISSING_FIELD, f"customer.{name} missing")

    if not is_str(raw["id"]) or not raw["id"]:
        raise ValidationError(INVALID_FIELD, "customer.id must be a non-empty string")
    if raw["segment"] not in SEGMENTS:
        raise ValidationError(INVALID_FIELD, f"bad customer.segment {raw['segment']!r}")
    if raw["age_band"] not in AGE_BANDS:
        raise ValidationError(INVALID_FIELD, f"bad customer.age_band {raw['age_band']!r}")
    for name in ("account_age_days", "last_active_days", "avg_monthly_out"):
        if not is_int(raw[name]) or raw[name] < 0:
            raise ValidationError(INVALID_FIELD, f"customer.{name} must be a non-negative integer")
    if not is_str(raw["home_geo"]):
        raise ValidationError(INVALID_FIELD, "customer.home_geo must be a string")
    return raw


# --------------------------------------------------------------------------
# Type specific validation
# --------------------------------------------------------------------------


def _validate_amount(event: dict) -> None:
    amount = event["amount"]
    if not is_int(amount):
        raise ValidationError(INVALID_FIELD, "amount must be an integer")
    if amount <= 0:
        raise ValidationError(INVALID_FIELD, "amount must be positive")


def _validate_nested_block(
    raw: Any, fields: tuple[str, ...], label: str, nullable: tuple[str, ...] = ()
) -> dict:
    if not isinstance(raw, dict):
        raise ValidationError(INVALID_FIELD, f"{label} must be an object")
    for name in fields:
        if name in nullable:
            continue
        if name not in raw or raw[name] is None:
            raise ValidationError(MISSING_FIELD, f"{label}.{name} missing")
    return raw


def _validate_accounts(config: dict) -> None:
    accounts = config["accounts"]
    if not isinstance(accounts, list):
        raise ValidationError(INVALID_FIELD, "config.accounts must be a list")
    for acc in accounts:
        _validate_nested_block(acc, ACCOUNT_FIELDS, "config.accounts[]")
        if not is_str(acc["account_id"]):
            raise ValidationError(INVALID_FIELD, "account_id must be a string")
        if not is_str(acc["customer_id"]):
            raise ValidationError(INVALID_FIELD, "customer_id must be a string")
        if not is_int(acc["balance"]):
            raise ValidationError(INVALID_FIELD, "balance must be an integer")


def _validate_config(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise ValidationError(INVALID_FIELD, "config must be an object")
    for name in CONFIG_FIELDS:
        if name not in raw or raw[name] is None:
            raise ValidationError(MISSING_FIELD, f"config.{name} missing")

    parse_ts(raw["night_start"])
    parse_ts(raw["night_end"])

    cap = raw["hold_capacity_per_hour"]
    if not is_int(cap) or cap < 0:
        raise ValidationError(INVALID_FIELD, "hold_capacity_per_hour must be a non-negative integer")

    gap = raw["gap_timeout_ms"]
    if not is_int(gap) or gap < 0:
        raise ValidationError(INVALID_FIELD, "gap_timeout_ms must be a non-negative integer")

    _validate_accounts(raw)
    return raw


def validate_event(event: Any) -> dict:
    """Validate a full event.

    Raises ValidationError with one of the 400-level codes.  Returns the
    event dictionary on success.  This function performs NO state changes.
    """
    event = validate_envelope(event)
    etype = event["type"]

    for name in REQUIRED_FIELDS.get(etype, ()):
        _require(event, name)

    if etype == "SESSION_START":
        _validate_config(event["config"])

    elif etype == "RULES_UPDATE":
        if not isinstance(event["rules"], dict):
            raise ValidationError(INVALID_FIELD, "rules must be an object")

    elif etype == "SESSION_END":
        pass

    elif etype == "LOGIN":
        validate_customer(event["customer"])
        if not is_str(event["device_id"]):
            raise ValidationError(INVALID_FIELD, "device_id must be a string")
        if not is_str(event["geo"]):
            raise ValidationError(INVALID_FIELD, "geo must be a string")
        if not isinstance(event["success"], bool):
            raise ValidationError(INVALID_FIELD, "success must be a boolean")

    elif etype == "DEVICE_CHANGE":
        validate_customer(event["customer"])
        for name in ("old_device_id", "new_device_id"):
            if not is_str(event[name]):
                raise ValidationError(INVALID_FIELD, f"{name} must be a string")

    elif etype == "SIM_SWAP":
        validate_customer(event["customer"])

    elif etype == "PASSWORD_RESET":
        validate_customer(event["customer"])
        if not is_str(event["device_id"]):
            raise ValidationError(INVALID_FIELD, "device_id must be a string")
        if not is_str(event["method"]):
            raise ValidationError(INVALID_FIELD, "method must be a string")

    elif etype == "BENEFICIARY_ADD":
        validate_customer(event["customer"])
        _validate_nested_block(event["beneficiary"], BENEFICIARY_FIELDS, "beneficiary")
        if not is_str(event["beneficiary"]["account_id"]):
            raise ValidationError(INVALID_FIELD, "beneficiary.account_id must be a string")

    elif etype == "ANALYST_VERDICT":
        ref = event["ref_seq"]
        if not is_int(ref) or ref <= 0:
            raise ValidationError(INVALID_FIELD, "ref_seq must be a positive integer")
        if event["verdict"] not in VERDICTS:
            raise ValidationError(INVALID_FIELD, f"bad verdict {event['verdict']!r}")

    elif etype == "TRANSFER":
        validate_customer(event["customer"])
        if not is_str(event["account_id"]):
            raise ValidationError(INVALID_FIELD, "account_id must be a string")
        _validate_amount(event)
        if event["rail"] not in RAILS:
            raise ValidationError(INVALID_FIELD, f"bad rail {event['rail']!r}")
        if not is_str(event["device_id"]):
            raise ValidationError(INVALID_FIELD, "device_id must be a string")
        if not is_str(event["geo"]):
            raise ValidationError(INVALID_FIELD, "geo must be a string")
        # first_seen may be null, but the key must exist.  Check the key first.
        cp_raw = event["counterparty"]
        if not isinstance(cp_raw, dict):
            raise ValidationError(INVALID_FIELD, "counterparty must be an object")
        if "first_seen" not in cp_raw:
            raise ValidationError(MISSING_FIELD, "counterparty.first_seen missing")
        cp = _validate_nested_block(
            cp_raw, COUNTERPARTY_FIELDS, "counterparty", nullable=("first_seen",)
        )
        if not is_str(cp["account_id"]):
            raise ValidationError(INVALID_FIELD, "counterparty.account_id must be a string")
        if not is_str(cp["bank"]):
            raise ValidationError(INVALID_FIELD, "counterparty.bank must be a string")
        if not is_str(cp["name"]):
            raise ValidationError(INVALID_FIELD, "counterparty.name must be a string")
        parse_date(cp["first_seen"])
        memo = event.get("memo")
        if memo is not None and not is_str(memo):
            raise ValidationError(INVALID_FIELD, "memo must be a string or null")

    elif etype == "MFS_CASHOUT":
        validate_customer(event["customer"])
        if not is_str(event["account_id"]):
            raise ValidationError(INVALID_FIELD, "account_id must be a string")
        _validate_amount(event)
        if not is_str(event["agent_id"]):
            raise ValidationError(INVALID_FIELD, "agent_id must be a string")
        if not is_str(event["geo"]):
            raise ValidationError(INVALID_FIELD, "geo must be a string")
        memo = event.get("memo")
        if memo is not None and not is_str(memo):
            raise ValidationError(INVALID_FIELD, "memo must be a string or null")

    elif etype == "CARD_TXN":
        validate_customer(event["customer"])
        if not is_str(event["account_id"]):
            raise ValidationError(INVALID_FIELD, "account_id must be a string")
        _validate_amount(event)
        if not is_str(event["card_id"]):
            raise ValidationError(INVALID_FIELD, "card_id must be a string")
        _validate_nested_block(event["merchant"], MERCHANT_FIELDS, "merchant")
        for name in MERCHANT_FIELDS:
            if not is_str(event["merchant"][name]):
                raise ValidationError(INVALID_FIELD, f"merchant.{name} must be a string")
        if event["entry_mode"] not in ENTRY_MODES:
            raise ValidationError(INVALID_FIELD, f"bad entry_mode {event['entry_mode']!r}")

    elif etype == "BILL_PAY":
        validate_customer(event["customer"])
        if not is_str(event["account_id"]):
            raise ValidationError(INVALID_FIELD, "account_id must be a string")
        _validate_amount(event)
        if not is_str(event["biller_category"]):
            raise ValidationError(INVALID_FIELD, "biller_category must be a string")

    elif etype == "SALARY_CREDIT":
        validate_customer(event["customer"])
        if not is_str(event["account_id"]):
            raise ValidationError(INVALID_FIELD, "account_id must be a string")
        _validate_amount(event)
        if not is_str(event["source"]):
            raise ValidationError(INVALID_FIELD, "source must be a string")

    elif etype == "REMITTANCE_IN":
        validate_customer(event["customer"])
        if not is_str(event["account_id"]):
            raise ValidationError(INVALID_FIELD, "account_id must be a string")
        _validate_amount(event)
        if not is_str(event["source_country"]):
            raise ValidationError(INVALID_FIELD, "source_country must be a string")

    return event


# --------------------------------------------------------------------------
# Payload comparison (section 2, PAYLOAD_MISMATCH)
# --------------------------------------------------------------------------


def payload_fingerprint(event: dict) -> str:
    """Stable representation of the payload ignoring ``received_at``.

    Used to decide whether a repeated seq carries the same payload.
    """
    trimmed = {k: v for k, v in event.items() if k != "received_at"}
    return json.dumps(trimmed, sort_keys=True, separators=(",", ":"), default=str)
