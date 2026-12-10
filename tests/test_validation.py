import asyncio
import copy

import httpx
import pytest

from app.main import app
from app.session import reset_sessions
from app.validate import validate_event


def _customer() -> dict:
    return {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 365,
        "last_active_days": 0,
        "avg_monthly_out": 0,
        "home_geo": "Dhaka",
    }


def _envelope(ev_type: str, seq: int = 2) -> dict:
    return {
        "session_id": "S-VAL",
        "seq": seq,
        "type": ev_type,
        "ts": "2026-12-10T22:10:00+06:00",
        "received_at": "2026-12-10T22:10:03+06:00",
    }


def _valid_events() -> dict[str, dict]:
    return {
        "SESSION_START": {
            **_envelope("SESSION_START", seq=1),
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 1500,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}],
                "rules": {
                    "version": "R-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [],
                },
            },
        },
        "SESSION_END": _envelope("SESSION_END"),
        "RULES_UPDATE": {
            **_envelope("RULES_UPDATE"),
            "rules": {
                "version": "R-2",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
        "ANALYST_VERDICT": {**_envelope("ANALYST_VERDICT"), "ref_seq": 2, "verdict": "FRAUD"},
        "LOGIN": {
            **_envelope("LOGIN"),
            "customer": _customer(),
            "device_id": "D-1",
            "geo": "Dhaka",
            "success": True,
        },
        "SIM_SWAP": {**_envelope("SIM_SWAP"), "customer": _customer()},
        "DEVICE_CHANGE": {
            **_envelope("DEVICE_CHANGE"),
            "customer": _customer(),
            "old_device_id": "D-1",
            "new_device_id": "D-2",
        },
        "PASSWORD_RESET": {
            **_envelope("PASSWORD_RESET"),
            "customer": _customer(),
            "device_id": "D-1",
            "method": "SMS_OTP",
        },
        "BENEFICIARY_ADD": {
            **_envelope("BENEFICIARY_ADD"),
            "customer": _customer(),
            "beneficiary": {"account_id": "X-1", "bank": "Sonali", "name": "Karim"},
        },
        "SALARY_CREDIT": {
            **_envelope("SALARY_CREDIT"),
            "customer": _customer(),
            "account_id": "A-1",
            "amount": 5000,
            "source": "Employer Ltd",
        },
        "REMITTANCE_IN": {
            **_envelope("REMITTANCE_IN"),
            "customer": _customer(),
            "account_id": "A-1",
            "amount": 10000,
            "source_country": "AE",
        },
        "BILL_PAY": {
            **_envelope("BILL_PAY"),
            "customer": _customer(),
            "account_id": "A-1",
            "amount": 500,
            "biller_category": "ELECTRICITY",
        },
        "MFS_CASHOUT": {
            **_envelope("MFS_CASHOUT"),
            "customer": _customer(),
            "account_id": "A-1",
            "amount": 2000,
            "agent_id": "AG-1",
            "geo": "Dhaka",
        },
        "CARD_TXN": {
            **_envelope("CARD_TXN"),
            "customer": _customer(),
            "account_id": "A-1",
            "amount": 1200,
            "card_id": "CARD-1",
            "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
            "entry_mode": "POS",
        },
        "TRANSFER": {
            **_envelope("TRANSFER"),
            "customer": _customer(),
            "account_id": "A-1",
            "amount": 3000,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {
                "account_id": "X-1",
                "bank": "Eastern Bank",
                "name": "Rakib Traders",
                "first_seen": None,
            },
        },
    }


def test_all_15_valid_event_types_pass() -> None:
    events = _valid_events()
    assert validate_event(events["SESSION_START"], False, set()) is None
    # Duplicate SESSION_START when session exists must still validate
    assert validate_event(events["SESSION_START"], True, {"A-1"}) is None

    for ev_type, ev in events.items():
        if ev_type == "SESSION_START":
            continue
        assert validate_event(ev, True, {"A-1"}) is None, ev_type


def test_optional_fields_and_extra_fields_allowed() -> None:
    events = _valid_events()

    tr_no_memo = copy.deepcopy(events["TRANSFER"])
    tr_no_memo["extra_unlisted_field"] = {"foo": [1, 2]}
    tr_no_memo["counterparty"]["first_seen"] = "2026-11-01"
    assert validate_event(tr_no_memo, True, {"A-1"}) is None

    tr_null_memo = copy.deepcopy(events["TRANSFER"])
    tr_null_memo["memo"] = None
    assert validate_event(tr_null_memo, True, {"A-1"}) is None

    tr_str_memo = copy.deepcopy(events["TRANSFER"])
    tr_str_memo["memo"] = ""
    assert validate_event(tr_str_memo, True, {"A-1"}) is None

    mfs_memo = copy.deepcopy(events["MFS_CASHOUT"])
    mfs_memo["memo"] = "cash out টেক্সট"
    assert validate_event(mfs_memo, True, {"A-1"}) is None

    tr_internal = copy.deepcopy(events["TRANSFER"])
    tr_internal["rail"] = "INTERNAL"
    tr_internal["counterparty"]["account_id"] = "A-2"
    assert validate_event(tr_internal, True, {"A-1", "A-2"}) is None


@pytest.mark.parametrize("field", ["session_id", "seq", "type", "ts", "received_at"])
def test_missing_or_null_envelope_fields(field: str) -> None:
    ev = _valid_events()["LOGIN"]
    missing = copy.deepcopy(ev)
    del missing[field]
    assert validate_event(missing, True, {"A-1"}) == "MISSING_FIELD"

    nulled = copy.deepcopy(ev)
    nulled[field] = None
    assert validate_event(nulled, True, {"A-1"}) == "MISSING_FIELD"


def test_missing_type_specific_and_nested_fields() -> None:
    events = _valid_events()

    # TRANSFER without counterparty.first_seen key -> MISSING_FIELD
    tr_no_fs = copy.deepcopy(events["TRANSFER"])
    del tr_no_fs["counterparty"]["first_seen"]
    assert validate_event(tr_no_fs, True, {"A-1"}) == "MISSING_FIELD"

    # Required fields per event type (absent and null)
    checks = [
        ("SESSION_START", ["config"]),
        ("RULES_UPDATE", ["rules"]),
        ("ANALYST_VERDICT", ["ref_seq", "verdict"]),
        ("LOGIN", ["customer", "device_id", "geo", "success"]),
        ("SIM_SWAP", ["customer"]),
        ("DEVICE_CHANGE", ["customer", "old_device_id", "new_device_id"]),
        ("PASSWORD_RESET", ["customer", "device_id", "method"]),
        ("BENEFICIARY_ADD", ["customer", "beneficiary"]),
        ("SALARY_CREDIT", ["customer", "account_id", "amount", "source"]),
        ("REMITTANCE_IN", ["customer", "account_id", "amount", "source_country"]),
        ("BILL_PAY", ["customer", "account_id", "amount", "biller_category"]),
        ("MFS_CASHOUT", ["customer", "account_id", "amount", "agent_id", "geo"]),
        ("CARD_TXN", ["customer", "account_id", "amount", "card_id", "merchant", "entry_mode"]),
        ("TRANSFER", ["customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"]),
    ]
    for ev_type, fields in checks:
        session_exists = ev_type != "SESSION_START"
        accounts = {"A-1"} if session_exists else set()
        for f in fields:
            ev1 = copy.deepcopy(events[ev_type])
            del ev1[f]
            assert validate_event(ev1, session_exists, accounts) == "MISSING_FIELD"
            ev2 = copy.deepcopy(events[ev_type])
            ev2[f] = None
            assert validate_event(ev2, session_exists, accounts) == "MISSING_FIELD"

    # Nested customer fields
    for f in ("id", "segment", "age_band", "account_age_days", "last_active_days", "avg_monthly_out", "home_geo"):
        ev = copy.deepcopy(events["SIM_SWAP"])
        del ev["customer"][f]
        assert validate_event(ev, True, {"A-1"}) == "MISSING_FIELD"

    # Nested config fields
    for f in ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"):
        ev = copy.deepcopy(events["SESSION_START"])
        del ev["config"][f]
        assert validate_event(ev, False, set()) == "MISSING_FIELD"

    # Nested merchant / beneficiary / counterparty fields
    ev_card = copy.deepcopy(events["CARD_TXN"])
    del ev_card["merchant"]["category"]
    assert validate_event(ev_card, True, {"A-1"}) == "MISSING_FIELD"

    ev_ben = copy.deepcopy(events["BENEFICIARY_ADD"])
    del ev_ben["beneficiary"]["bank"]
    assert validate_event(ev_ben, True, {"A-1"}) == "MISSING_FIELD"


def test_invalid_fields_and_python_bool_trap() -> None:
    events = _valid_events()

    # Amount traps: 0, negative, float, bool, string
    for bad_amount in (0, -50, 100.0, 10.5, True, False, "100"):
        ev = copy.deepcopy(events["TRANSFER"])
        ev["amount"] = bad_amount
        assert validate_event(ev, True, {"A-1"}) == "INVALID_FIELD"

    # Seq traps
    for bad_seq in (0, -1, 1.0, True, False, "1"):
        ev = copy.deepcopy(events["LOGIN"])
        ev["seq"] = bad_seq
        assert validate_event(ev, True, {"A-1"}) == "INVALID_FIELD"

    # ref_seq traps
    for bad_ref in (0, -2, 2.0, True, "2"):
        ev = copy.deepcopy(events["ANALYST_VERDICT"])
        ev["ref_seq"] = bad_ref
        assert validate_event(ev, True, {"A-1"}) == "INVALID_FIELD"

    # Timestamp traps
    for bad_ts in (
        "2026-12-10T22:10:00Z",
        "2026-12-10T22:10:00+00:00",
        "2026-12-10T22:10:00",
        "2026-12-10T22:10:00.123+06:00",
        "2026-02-30T22:10:00+06:00",
        "2026-12-10T25:10:00+06:00",
        "2026-12-10T22:10:00+06:00\n",
        123456,
    ):
        ev = copy.deepcopy(events["LOGIN"])
        ev["ts"] = bad_ts
        assert validate_event(ev, True, {"A-1"}) == "INVALID_FIELD"

        ev2 = copy.deepcopy(events["LOGIN"])
        ev2["received_at"] = bad_ts
        assert validate_event(ev2, True, {"A-1"}) == "INVALID_FIELD"

    # Date traps on first_seen
    for bad_date in ("2026-02-30", "10-12-2026", "2026-12-10T00:00:00+06:00", 20261210):
        ev = copy.deepcopy(events["TRANSFER"])
        ev["counterparty"]["first_seen"] = bad_date
        assert validate_event(ev, True, {"A-1"}) == "INVALID_FIELD"

    # Enum checks
    ev_rail = copy.deepcopy(events["TRANSFER"])
    ev_rail["rail"] = "SWIFT"
    assert validate_event(ev_rail, True, {"A-1"}) == "INVALID_FIELD"

    ev_entry = copy.deepcopy(events["CARD_TXN"])
    ev_entry["entry_mode"] = "SWIPE"
    assert validate_event(ev_entry, True, {"A-1"}) == "INVALID_FIELD"

    ev_verdict = copy.deepcopy(events["ANALYST_VERDICT"])
    ev_verdict["verdict"] = "UNKNOWN"
    assert validate_event(ev_verdict, True, {"A-1"}) == "INVALID_FIELD"

    ev_seg = copy.deepcopy(events["LOGIN"])
    ev_seg["customer"]["segment"] = "VIP"
    assert validate_event(ev_seg, True, {"A-1"}) == "INVALID_FIELD"

    ev_age = copy.deepcopy(events["LOGIN"])
    ev_age["customer"]["age_band"] = "65+"
    assert validate_event(ev_age, True, {"A-1"}) == "INVALID_FIELD"

    # success must be bool
    for bad_success in (1, 0, "true"):
        ev = copy.deepcopy(events["LOGIN"])
        ev["success"] = bad_success
        assert validate_event(ev, True, {"A-1"}) == "INVALID_FIELD"

    # memo non-string
    ev_memo = copy.deepcopy(events["TRANSFER"])
    ev_memo["memo"] = 123
    assert validate_event(ev_memo, True, {"A-1"}) == "INVALID_FIELD"

    # Negative / bool counts in customer or config
    ev_neg = copy.deepcopy(events["SIM_SWAP"])
    ev_neg["customer"]["avg_monthly_out"] = -1
    assert validate_event(ev_neg, True, {"A-1"}) == "INVALID_FIELD"

    ev_bool_cnt = copy.deepcopy(events["SIM_SWAP"])
    ev_bool_cnt["customer"]["account_age_days"] = True
    assert validate_event(ev_bool_cnt, True, {"A-1"}) == "INVALID_FIELD"


def test_unknown_type_session_and_account() -> None:
    events = _valid_events()

    ev_type = copy.deepcopy(events["LOGIN"])
    ev_type["type"] = "WIRE_TRANSFER"
    assert validate_event(ev_type, True, {"A-1"}) == "UNKNOWN_TYPE"
    assert validate_event(ev_type, False, set()) == "UNKNOWN_TYPE"

    assert validate_event(events["LOGIN"], False, set()) == "UNKNOWN_SESSION"
    assert validate_event(events["SESSION_END"], False, set()) == "UNKNOWN_SESSION"

    for money_type in ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN"):
        ev = copy.deepcopy(events[money_type])
        ev["account_id"] = "A-UNKNOWN"
        assert validate_event(ev, True, {"A-1"}) == "UNKNOWN_ACCOUNT"

    tr_int = copy.deepcopy(events["TRANSFER"])
    tr_int["rail"] = "INTERNAL"
    tr_int["counterparty"]["account_id"] = "A-NOPE"
    assert validate_event(tr_int, True, {"A-1"}) == "UNKNOWN_ACCOUNT"


def test_http_400_errors_do_not_consume_seq_or_mutate_state() -> None:
    async def run() -> None:
        reset_sessions()
        events = _valid_events()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # MALFORMED_JSON: invalid syntax, non-object JSON, NaN constant
            for raw in (b"{bad json", b"[1, 2, 3]", b'{"a": NaN}'):
                resp = await client.post("/decide", content=raw)
                assert resp.status_code == 400
                assert resp.json() == {"error": "MALFORMED_JSON"}

            # UNKNOWN_SESSION before SESSION_START
            r_unk = await client.post("/decide", json=events["LOGIN"])
            assert r_unk.status_code == 400
            assert r_unk.json() == {"error": "UNKNOWN_SESSION"}

            # Start session
            r_start = await client.post("/decide", json=events["SESSION_START"])
            assert r_start.status_code == 200

            # Bad seq=2 events must return 400 and NOT consume seq=2
            bad_missing = copy.deepcopy(events["BILL_PAY"])
            del bad_missing["biller_category"]
            r_miss = await client.post("/decide", json=bad_missing)
            assert r_miss.status_code == 400
            assert r_miss.json() == {"error": "MISSING_FIELD"}

            bad_amount = copy.deepcopy(events["BILL_PAY"])
            bad_amount["amount"] = -10
            r_inv = await client.post("/decide", json=bad_amount)
            assert r_inv.status_code == 400
            assert r_inv.json() == {"error": "INVALID_FIELD"}

            bad_type = copy.deepcopy(events["BILL_PAY"])
            bad_type["type"] = "CRYPTO_SEND"
            r_type = await client.post("/decide", json=bad_type)
            assert r_type.status_code == 400
            assert r_type.json() == {"error": "UNKNOWN_TYPE"}

            bad_acct = copy.deepcopy(events["BILL_PAY"])
            bad_acct["account_id"] = "A-999"
            r_acct = await client.post("/decide", json=bad_acct)
            assert r_acct.status_code == 400
            assert r_acct.json() == {"error": "UNKNOWN_ACCOUNT"}

            # Now send valid seq=2: succeeds and debits from opening 1000 -> 500
            r_ok = await client.post("/decide", json=events["BILL_PAY"])
            assert r_ok.status_code == 200
            assert r_ok.json()["balance_after"] == 500
        reset_sessions()

    asyncio.run(run())
