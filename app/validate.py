from __future__ import annotations

import re
from datetime import datetime
from typing import Any

VALID_EVENT_TYPES = frozenset(
    {
        "ANALYST_VERDICT",
        "BENEFICIARY_ADD",
        "BILL_PAY",
        "CARD_TXN",
        "DEVICE_CHANGE",
        "LOGIN",
        "MFS_CASHOUT",
        "PASSWORD_RESET",
        "REMITTANCE_IN",
        "RULES_UPDATE",
        "SALARY_CREDIT",
        "SESSION_END",
        "SESSION_START",
        "SIM_SWAP",
        "TRANSFER",
    }
)

MONEY_IN_TYPES = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES

VALID_RAILS = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
VALID_ENTRY_MODES = frozenset({"ONLINE", "POS"})
VALID_VERDICTS = frozenset({"FRAUD", "LEGIT"})
VALID_SEGMENTS = frozenset(
    {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
)
VALID_AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})

_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_valid_ts(value: Any) -> bool:
    if not isinstance(value, str) or _TS_RE.fullmatch(value) is None:
        return False
    try:
        datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return False
    return True


def _is_valid_date(value: Any) -> bool:
    if not isinstance(value, str) or _DATE_RE.fullmatch(value) is None:
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _require_str(obj: dict[str, Any], key: str) -> str | None:
    if key not in obj or obj[key] is None:
        return "MISSING_FIELD"
    if not isinstance(obj[key], str):
        return "INVALID_FIELD"
    return None


def _require_int(obj: dict[str, Any], key: str, *, minimum: int = 0) -> str | None:
    if key not in obj or obj[key] is None:
        return "MISSING_FIELD"
    val = obj[key]
    if not _is_int(val) or val < minimum:
        return "INVALID_FIELD"
    return None


def _require_enum(obj: dict[str, Any], key: str, allowed: frozenset[str]) -> str | None:
    err = _require_str(obj, key)
    if err is not None:
        return err
    if obj[key] not in allowed:
        return "INVALID_FIELD"
    return None


def _require_ts(obj: dict[str, Any], key: str) -> str | None:
    if key not in obj or obj[key] is None:
        return "MISSING_FIELD"
    if not _is_valid_ts(obj[key]):
        return "INVALID_FIELD"
    return None


def _validate_customer(event: dict[str, Any]) -> str | None:
    if "customer" not in event or event["customer"] is None:
        return "MISSING_FIELD"
    cust = event["customer"]
    if not isinstance(cust, dict):
        return "INVALID_FIELD"

    for check in (
        _require_str(cust, "id"),
        _require_enum(cust, "segment", VALID_SEGMENTS),
        _require_enum(cust, "age_band", VALID_AGE_BANDS),
        _require_int(cust, "account_age_days", minimum=0),
        _require_int(cust, "last_active_days", minimum=0),
        _require_int(cust, "avg_monthly_out", minimum=0),
        _require_str(cust, "home_geo"),
    ):
        if check is not None:
            return check
    return None


def _validate_config(event: dict[str, Any]) -> str | None:
    if "config" not in event or event["config"] is None:
        return "MISSING_FIELD"
    cfg = event["config"]
    if not isinstance(cfg, dict):
        return "INVALID_FIELD"

    for check in (
        _require_ts(cfg, "night_start"),
        _require_ts(cfg, "night_end"),
        _require_int(cfg, "hold_capacity_per_hour", minimum=0),
        _require_int(cfg, "gap_timeout_ms", minimum=0),
    ):
        if check is not None:
            return check

    if "accounts" not in cfg or cfg["accounts"] is None:
        return "MISSING_FIELD"
    if not isinstance(cfg["accounts"], list):
        return "INVALID_FIELD"
    for acc in cfg["accounts"]:
        if not isinstance(acc, dict):
            return "INVALID_FIELD"
        for check in (
            _require_str(acc, "account_id"),
            _require_str(acc, "customer_id"),
            _require_int(acc, "balance", minimum=0),
        ):
            if check is not None:
                return check

    if "rules" not in cfg or cfg["rules"] is None:
        return "MISSING_FIELD"
    if not isinstance(cfg["rules"], dict):
        return "INVALID_FIELD"
    return None


def _validate_counterparty(event: dict[str, Any]) -> str | None:
    if "counterparty" not in event or event["counterparty"] is None:
        return "MISSING_FIELD"
    cp = event["counterparty"]
    if not isinstance(cp, dict):
        return "INVALID_FIELD"

    for check in (
        _require_str(cp, "account_id"),
        _require_str(cp, "bank"),
        _require_str(cp, "name"),
    ):
        if check is not None:
            return check

    if "first_seen" not in cp:
        return "MISSING_FIELD"
    if cp["first_seen"] is not None and not _is_valid_date(cp["first_seen"]):
        return "INVALID_FIELD"
    return None


def _validate_beneficiary(event: dict[str, Any]) -> str | None:
    if "beneficiary" not in event or event["beneficiary"] is None:
        return "MISSING_FIELD"
    ben = event["beneficiary"]
    if not isinstance(ben, dict):
        return "INVALID_FIELD"

    for check in (
        _require_str(ben, "account_id"),
        _require_str(ben, "bank"),
        _require_str(ben, "name"),
    ):
        if check is not None:
            return check
    return None


def _validate_merchant(event: dict[str, Any]) -> str | None:
    if "merchant" not in event or event["merchant"] is None:
        return "MISSING_FIELD"
    merch = event["merchant"]
    if not isinstance(merch, dict):
        return "INVALID_FIELD"

    for check in (
        _require_str(merch, "id"),
        _require_str(merch, "category"),
        _require_str(merch, "country"),
    ):
        if check is not None:
            return check
    return None


def _validate_optional_memo(event: dict[str, Any]) -> str | None:
    memo = event.get("memo")
    if memo is not None and not isinstance(memo, str):
        return "INVALID_FIELD"
    return None


def validate_event(event: dict, session_exists: bool, accounts: set[str]) -> str | None:
    """Validate one parsed event dict against the Night Watch request schema."""
    if not isinstance(event, dict):
        return "INVALID_FIELD"

    for check in (
        _require_str(event, "session_id"),
        _require_int(event, "seq", minimum=1),
        _require_str(event, "type"),
    ):
        if check is not None:
            return check

    ev_type = event["type"]
    if ev_type not in VALID_EVENT_TYPES:
        return "UNKNOWN_TYPE"

    for check in (_require_ts(event, "ts"), _require_ts(event, "received_at")):
        if check is not None:
            return check

    if ev_type != "SESSION_START" and not session_exists:
        return "UNKNOWN_SESSION"

    if ev_type == "SESSION_START":
        return _validate_config(event)

    if ev_type == "SESSION_END":
        return None

    if ev_type == "RULES_UPDATE":
        if "rules" not in event or event["rules"] is None:
            return "MISSING_FIELD"
        if not isinstance(event["rules"], dict):
            return "INVALID_FIELD"
        return None

    if ev_type == "ANALYST_VERDICT":
        return _require_int(event, "ref_seq", minimum=1) or _require_enum(
            event, "verdict", VALID_VERDICTS
        )

    cust_err = _validate_customer(event)
    if cust_err is not None:
        return cust_err

    if ev_type == "SIM_SWAP":
        return None

    if ev_type == "LOGIN":
        for check in (_require_str(event, "device_id"), _require_str(event, "geo")):
            if check is not None:
                return check
        if "success" not in event or event["success"] is None:
            return "MISSING_FIELD"
        if not isinstance(event["success"], bool):
            return "INVALID_FIELD"
        return None

    if ev_type == "DEVICE_CHANGE":
        return _require_str(event, "old_device_id") or _require_str(event, "new_device_id")

    if ev_type == "PASSWORD_RESET":
        return _require_str(event, "device_id") or _require_str(event, "method")

    if ev_type == "BENEFICIARY_ADD":
        return _validate_beneficiary(event)

    # All remaining types are money events (MONEY_TYPES).
    for check in (
        _require_str(event, "account_id"),
        _require_int(event, "amount", minimum=1),
    ):
        if check is not None:
            return check

    if ev_type == "SALARY_CREDIT":
        err = _require_str(event, "source")
    elif ev_type == "REMITTANCE_IN":
        err = _require_str(event, "source_country")
    elif ev_type == "BILL_PAY":
        err = _require_str(event, "biller_category")
    elif ev_type == "MFS_CASHOUT":
        err = (
            _require_str(event, "agent_id")
            or _require_str(event, "geo")
            or _validate_optional_memo(event)
        )
    elif ev_type == "CARD_TXN":
        err = (
            _require_str(event, "card_id")
            or _validate_merchant(event)
            or _require_enum(event, "entry_mode", VALID_ENTRY_MODES)
        )
    elif ev_type == "TRANSFER":
        err = (
            _require_enum(event, "rail", VALID_RAILS)
            or _require_str(event, "device_id")
            or _require_str(event, "geo")
            or _validate_counterparty(event)
            or _validate_optional_memo(event)
        )
    else:
        return "UNKNOWN_TYPE"

    if err is not None:
        return err

    if event["account_id"] not in accounts:
        return "UNKNOWN_ACCOUNT"

    if ev_type == "TRANSFER" and event["rail"] == "INTERNAL":
        if event["counterparty"]["account_id"] not in accounts:
            return "UNKNOWN_ACCOUNT"

    return None
