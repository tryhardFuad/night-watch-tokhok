"""Night Watch fact and feature resolver.

Public contract:
    compute_fact(keyword, event, history, state) -> Any

`None` means missing/undefined. Counts and sums return zero when empty;
max/latest/minutes-since return None when no qualifying event exists.
"""
from __future__ import annotations

import re
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any

DHAKA_TZ = timezone(timedelta(hours=6))


OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_OUT_TYPES = OUT_TYPES

# Fixed count features: (event types, filter, matching key, window minutes)
COUNT_FIXED = {
    "f.bills_20m": ({"BILL_PAY"}, None, "account_id", 20),
    "f.card_30m": ({"CARD_TXN"}, None, "card_id", 30),
    "f.card_cnt_5m": ({"CARD_TXN"}, None, "card_id", 5),
    "f.card_count_10m": ({"CARD_TXN"}, None, "card_id", 10),
    "f.card_txn_15m": ({"CARD_TXN"}, None, "card_id", 15),
    "f.cash_count_60m": ({"MFS_CASHOUT"}, None, "customer.id", 60),
    "f.cashouts_10m": ({"MFS_CASHOUT"}, None, "account_id", 10),
    "f.dev_big_60m": ({"TRANSFER", "MFS_CASHOUT"}, "amount_ge_10000", "device_id", 60),
    "f.dev_fail_30m": ({"LOGIN"}, "success_false", "device_id", 30),
    "f.failed_25m": ({"LOGIN"}, "success_false", "customer.id", 25),
    "f.out_cnt_60m": (OUT_TYPES, None, "account_id", 60),
    "f.small_card_10m": ({"CARD_TXN"}, "amount_le_100", "card_id", 10),
}

DISTINCT_FIXED = {
    "f.agents_90m": ("agent_id", {"MFS_CASHOUT"}, "account_id", 90, True),
    "f.cp_senders_30m": ("account_id", {"TRANSFER"}, "counterparty.account_id", 30, True),
    "f.dev_people_60m": ("customer.id", {"LOGIN", "TRANSFER"}, "device_id", 60, False),
    "f.devices_60m": ("device_id", {"LOGIN"}, "customer.id", 60, False),
    "f.payers_60m": ("account_id", {"TRANSFER"}, "counterparty.account_id", 60, False),
    "f.senders_15m": ("account_id", {"TRANSFER"}, "counterparty.account_id", 15, True),
    "f.senders_to_cp_60m": ("account_id", {"TRANSFER"}, "counterparty.account_id", 60, True),
}

MAX_FIXED = {
    "f.card_max_120m": ({"CARD_TXN"}, "card_id", 120, True),
    "f.card_max_30m": ({"CARD_TXN"}, "card_id", 30, False),
    "f.cash_max_45m": ({"MFS_CASHOUT"}, "account_id", 45, False),
    "f.tr_max_60m": ({"TRANSFER"}, "account_id", 60, False),
}

SUM_FIXED = {
    "f.cust_amt_60m": ({"TRANSFER", "LOGIN"}, None, "customer.id", 60, False),
    "f.out_new_sum_90m": ({"TRANSFER"}, "first_seen_missing", "account_id", 90, False),
    "f.out_sum_30m_inc": (OUT_TYPES, None, "account_id", 30, True),
}

LAST_VALUE = {
    "f.last_memo": ({"TRANSFER"}, "account_id", "memo"),
    "f.last_out_memo": ({"TRANSFER", "MFS_CASHOUT"}, "account_id", "memo"),
    "f.last_reset_method": ({"PASSWORD_RESET"}, "customer.id", "method"),
    "f.new_device": ({"DEVICE_CHANGE"}, "customer.id", "new_device_id"),
}

MINUTES_SINCE = {
    "f.mins_since_device_change": ({"DEVICE_CHANGE"}, None, "customer.id"),
    "f.mins_since_fail": ({"LOGIN"}, "success_false", "customer.id"),
    "f.mins_since_login": ({"LOGIN"}, "success_true", "customer.id"),
    "f.mins_since_out": (OUT_TYPES, None, "account_id"),
    "f.mins_since_reset": ({"PASSWORD_RESET"}, None, "customer.id"),
    "f.mins_since_sim_swap": ({"SIM_SWAP"}, None, "customer.id"),
}


def _path(obj: Any, dotted: str) -> Any:
    """Read a dotted dictionary path; return None for absent/null paths."""
    current = obj
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _present(obj: Any, dotted: str) -> bool:
    return _path(obj, dotted) is not None


def _same_json_value(left: Any, right: Any) -> bool:
    """JSON equality with booleans kept distinct from numbers."""
    if left is None or right is None:
        return left is right
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    return type(left) is type(right) and left == right


def _parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        # The challenge timestamps are ISO-8601 with an explicit +06:00 offset.
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed
    except (ValueError, TypeError):
        return None


def _qualifies_filter(ev: dict, filter_name: str | None) -> bool:
    if filter_name is None:
        return True
    if filter_name == "success_false":
        return ev.get("success") is False
    if filter_name == "success_true":
        return ev.get("success") is True
    if filter_name == "amount_ge_10000":
        amount = ev.get("amount")
        return type(amount) is int and amount >= 10000
    if filter_name == "amount_le_100":
        amount = ev.get("amount")
        return type(amount) is int and amount <= 100
    if filter_name == "first_seen_missing":
        return _path(ev, "counterparty.first_seen") is None
    return False


def _window_events(
    event: dict,
    history: list[dict],
    key: str,
    event_types: set[str],
    minutes: int,
    include_current: bool = False,
    filter_name: str | None = None,
) -> list[dict] | None:
    """Return qualifying history events; None means current key is missing."""
    current_key = _path(event, key)
    current_ts = _parse_ts(event.get("ts"))
    if current_key is None or current_ts is None:
        return None

    lower = current_ts - timedelta(minutes=minutes)
    selected = []
    for old in history:
        if not isinstance(old, dict) or old.get("type") not in event_types:
            continue
        old_key = _path(old, key)
        old_ts = _parse_ts(old.get("ts"))
        if old_key is None or old_ts is None:
            continue
        if not (lower <= old_ts <= current_ts):
            continue
        if not _same_json_value(old_key, current_key):
            continue
        if not _qualifies_filter(old, filter_name):
            continue
        selected.append(old)

    if include_current:
        if event.get("type") in event_types and _path(event, key) is not None:
            if _qualifies_filter(event, filter_name):
                selected.append(event)
    return selected


def _parameterized_keyword(keyword: str):
    match = re.fullmatch(r"f\.failed_logins_([1-9]\d*)m", keyword)
    if match and int(match.group(1)) in {20, 30, 45, 60}:
        return ("count", {"LOGIN"}, "success_false", "customer.id", int(match.group(1)), False)

    match = re.fullmatch(r"f\.out_count_([1-9]\d*)m", keyword)
    if match and int(match.group(1)) in {10, 15, 20, 25, 30}:
        return ("count", OUT_TYPES, None, "account_id", int(match.group(1)), False)

    match = re.fullmatch(r"f\.out_sum_([1-9]\d*)m", keyword)
    if match and int(match.group(1)) in {15, 30, 60, 90}:
        return ("sum", OUT_TYPES, None, "account_id", int(match.group(1)), False)
    return None


def _latest_matching(event: dict, history: list[dict], types: set[str], key: str,
                     filter_name: str | None = None) -> tuple[datetime, dict] | None:
    current_key = _path(event, key)
    current_ts = _parse_ts(event.get("ts"))
    if current_key is None or current_ts is None:
        return None
    best_order: tuple[datetime, int] | None = None
    best_event: dict | None = None
    for idx, old in enumerate(history):
        if not isinstance(old, dict) or old.get("type") not in types:
            continue
        old_key = _path(old, key)
        old_ts = _parse_ts(old.get("ts"))
        if old_key is None or old_ts is None or old_ts > current_ts:
            continue
        if not _same_json_value(old_key, current_key):
            continue
        if not _qualifies_filter(old, filter_name):
            continue
        order = (old_ts, idx)
        if best_order is None or order > best_order:
            best_order = order
            best_event = old
    if best_order is None or best_event is None:
        return None
    return best_order[0], best_event


def _history_latest(event: dict, history: list[dict], types: set[str], key: str,
                    value_field: str | None = None, filter_name: str | None = None):
    found = _latest_matching(event, history, types, key, filter_name)
    if found is None:
        return None
    latest = found[1]
    return latest if value_field is None else _path(latest, value_field)


def _minutes_since(event: dict, history: list[dict], types: set[str], key: str,
                   filter_name: str | None = None):
    found = _latest_matching(event, history, types, key, filter_name)
    if found is None:
        return None
    current_ts = _parse_ts(event.get("ts"))
    if current_ts is None:
        return None
    elapsed = (current_ts - found[0]).total_seconds()
    return math.floor(elapsed / 60)


def _distinct_count(events: list[dict], value_path: str) -> int:
    values = []
    for ev in events:
        value = _path(ev, value_path)
        if value is not None and not any(_same_json_value(value, seen) for seen in values):
            values.append(value)
    return len(values)


def _money_out(event: dict) -> bool:
    return event.get("type") in MONEY_OUT_TYPES


def _state_balance(state: dict, account_id: Any):
    """Read available balance from the common Night Watch state layouts."""
    if not isinstance(state, dict):
        return None
    for key in ("balances", "available_balances", "account_balances"):
        mapping = state.get(key)
        if isinstance(mapping, dict) and account_id in mapping:
            return mapping[account_id]
    accounts = state.get("accounts")
    if isinstance(accounts, dict) and account_id in accounts:
        account = accounts[account_id]
        if isinstance(account, dict):
            for key in ("balance", "available_balance"):
                if key in account:
                    return account[key]
    return None


def _confirmed_fraud(state: dict, payee: Any) -> bool:
    if not isinstance(state, dict) or payee is None:
        return False
    for key in ("confirmed_fraud_payees", "confirmed_fraud", "fraud_payees"):
        values = state.get(key)
        if isinstance(values, (set, list, tuple)):
            return any(_same_json_value(payee, value) for value in values)
        if isinstance(values, dict):
            return bool(values.get(payee, False))
    return False


def _beneficiary_add_minutes(event: dict, history: list[dict]):
    customer_id = _path(event, "customer.id")
    payee_id = _path(event, "counterparty.account_id")
    current_ts = _parse_ts(event.get("ts"))
    if customer_id is None or payee_id is None or current_ts is None:
        return None
    candidates = []
    for old in history:
        if not isinstance(old, dict) or old.get("type") != "BENEFICIARY_ADD":
            continue
        if not _same_json_value(_path(old, "customer.id"), customer_id):
            continue
        if not _same_json_value(_path(old, "beneficiary.account_id"), payee_id):
            continue
        old_ts = _parse_ts(old.get("ts"))
        if old_ts is not None and old_ts <= current_ts:
            candidates.append(old_ts)
    if not candidates:
        return None
    return math.floor((current_ts - max(candidates)).total_seconds() / 60)


def _builtin(keyword: str, event: dict, history: list[dict], state: dict):
    if keyword.startswith("event."):
        return _path(event, keyword[6:])

    if keyword not in {
        "account.balance", "txn.hour", "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg", "counterparty.is_new",
        "counterparty.first_seen_days", "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }:
        return None

    if keyword in {"account.balance", "txn.hour", "txn.geo_is_home",
                   "txn.amount_pct_of_monthly_avg"} and not _money_out(event):
        return None

    if keyword == "account.balance":
        return _state_balance(state, event.get("account_id"))

    if keyword == "txn.hour":
        ts = _parse_ts(event.get("ts"))
        return ts.astimezone(DHAKA_TZ).hour if ts else None

    if keyword == "txn.geo_is_home":
        geo = event.get("geo")
        home = _path(event, "customer.home_geo")
        if geo is None or home is None:
            return None
        return _same_json_value(geo, home)

    if keyword == "txn.amount_pct_of_monthly_avg":
        amount = event.get("amount")
        average = _path(event, "customer.avg_monthly_out")
        if type(amount) is not int or type(average) is not int:
            return None
        return (amount * 100) // max(1, average)

    if event.get("type") != "TRANSFER":
        return None

    cp = event.get("counterparty")
    first_seen = _path(event, "counterparty.first_seen")
    if keyword == "counterparty.is_new":
        # The documented definition is specifically first_seen == null.
        if not isinstance(cp, dict) or "first_seen" not in cp:
            return None
        return first_seen is None

    if keyword == "counterparty.first_seen_days":
        if not isinstance(first_seen, str):
            return None
        current_ts = _parse_ts(event.get("ts"))
        if current_ts is None:
            return None
        try:
            first_date = date.fromisoformat(first_seen)
        except ValueError:
            parsed_first = _parse_ts(first_seen)
            if parsed_first is None:
                return None
            first_date = parsed_first.astimezone(DHAKA_TZ).date()
        return (current_ts.astimezone(DHAKA_TZ).date() - first_date).days

    if keyword == "counterparty.confirmed_fraud":
        payee = _path(event, "counterparty.account_id")
        if payee is None:
            return None
        return _confirmed_fraud(state, payee)

    if keyword == "counterparty.mins_since_beneficiary_add":
        return _beneficiary_add_minutes(event, history)

    return None


def compute_fact(keyword: str, event: dict, history: list[dict], state: dict) -> Any:
    """Compute one documented Night Watch fact or feature.

    Unknown/undefined keywords return None. `history` must contain only prior,
    valid, processed events; the current event is supplied separately.
    """
    if not isinstance(keyword, str) or not isinstance(event, dict):
        return None
    history = history if isinstance(history, list) else []
    state = state if isinstance(state, dict) else {}

    # Event fields and built-ins.
    if keyword.startswith("event.") or keyword in {
        "account.balance", "txn.hour", "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg", "counterparty.is_new",
        "counterparty.first_seen_days", "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }:
        return _builtin(keyword, event, history, state)

    # Fixed and parameterized counts.
    if keyword in COUNT_FIXED:
        types, filter_name, key, window = COUNT_FIXED[keyword]
        events = _window_events(event, history, key, types, window, False, filter_name)
        return None if events is None else len(events)

    parameterized = _parameterized_keyword(keyword)
    if parameterized:
        kind, types, filter_name, key, window, include_current = parameterized
        events = _window_events(event, history, key, types, window, include_current, filter_name)
        if events is None:
            return None
        if kind == "count":
            return len(events)
        amounts = [ev["amount"] for ev in events if type(ev.get("amount")) is int]
        return sum(amounts)

    # Distinct-value counts.
    if keyword in DISTINCT_FIXED:
        value_path, types, key, window, include_current = DISTINCT_FIXED[keyword]
        events = _window_events(event, history, key, types, window, include_current)
        return None if events is None else _distinct_count(events, value_path)

    # Maximum amount.
    if keyword in MAX_FIXED:
        types, key, window, include_current = MAX_FIXED[keyword]
        events = _window_events(event, history, key, types, window, include_current)
        if events is None:
            return None
        amounts = [ev["amount"] for ev in events if type(ev.get("amount")) is int]
        return max(amounts) if amounts else None

    # Sums.
    if keyword in SUM_FIXED:
        types, filter_name, key, window, include_current = SUM_FIXED[keyword]
        events = _window_events(event, history, key, types, window, include_current, filter_name)
        if events is None:
            return None
        return sum(ev["amount"] for ev in events if type(ev.get("amount")) is int)

    # Parameterized sums are resolved above.
    if keyword in LAST_VALUE:
        types, key, value_field = LAST_VALUE[keyword]
        return _history_latest(event, history, types, key, value_field)

    if keyword in MINUTES_SINCE:
        types, filter_name, key = MINUTES_SINCE[keyword]
        return _minutes_since(event, history, types, key, filter_name)

    return None
