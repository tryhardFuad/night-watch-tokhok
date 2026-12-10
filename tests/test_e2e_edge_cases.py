import asyncio
import random

import httpx

from app.main import app
from app.session import reset_sessions


def _cust(cid: str = "C-1", home_geo: str = "Dhaka") -> dict:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 400,
        "last_active_days": 1,
        "avg_monthly_out": 10000,
        "home_geo": home_geo,
    }


def _ts(hhmmss: str) -> str:
    return f"2026-12-10T{hhmmss}+06:00"


def test_e2e_confirmed_fraud_freeze_and_beneficiary_add() -> None:
    async def run() -> None:
        reset_sessions()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r1 = await client.post(
                "/decide",
                json={
                    "session_id": "S-E2E-1",
                    "seq": 1,
                    "type": "SESSION_START",
                    "ts": _ts("22:00:00"),
                    "received_at": _ts("22:00:00"),
                    "config": {
                        "night_start": _ts("22:00:00"),
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 3,
                        "gap_timeout_ms": 500,
                        "accounts": [
                            {"account_id": "A-1", "customer_id": "C-1", "balance": 5000},
                            {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
                        ],
                        "rules": {
                            "version": "R-1",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [
                                {
                                    "id": "R-FRAUD-PAYEE",
                                    "priority": 5,
                                    "enabled": True,
                                    "text": "If the payee is confirmed fraudulent, then decline it as mule activity, freeze the account, and don't check any further rules.",
                                },
                                {
                                    "id": "R-BEN-NEW",
                                    "priority": 10,
                                    "enabled": True,
                                    "text": "If the minutes since the customer last added this payee is 10 or less, hold it for the analysts as a social engineering scam, and keep checking the rest.",
                                },
                            ],
                        },
                    },
                },
            )
            assert r1.status_code == 200

            # seq=2: C-1 adds X-BAD as beneficiary at 22:05:00
            r2 = await client.post(
                "/decide",
                json={
                    "session_id": "S-E2E-1",
                    "seq": 2,
                    "type": "BENEFICIARY_ADD",
                    "ts": _ts("22:05:00"),
                    "received_at": _ts("22:05:01"),
                    "customer": _cust("C-1"),
                    "beneficiary": {"account_id": "X-BAD", "bank": "DBBL", "name": "Bad"},
                },
            )
            assert r2.status_code == 200

            # seq=3: C-1 transfers to X-BAD at 22:10:00 -> 5 mins since beneficiary add -> HOLD
            r3 = await client.post(
                "/decide",
                json={
                    "session_id": "S-E2E-1",
                    "seq": 3,
                    "type": "TRANSFER",
                    "ts": _ts("22:10:00"),
                    "received_at": _ts("22:10:01"),
                    "customer": _cust("C-1"),
                    "account_id": "A-1",
                    "amount": 1000,
                    "rail": "NPSB",
                    "device_id": "D-1",
                    "geo": "Dhaka",
                    "counterparty": {"account_id": "X-BAD", "bank": "DBBL", "name": "Bad", "first_seen": None},
                },
            )
            assert r3.status_code == 200
            b3 = r3.json()
            assert b3["decision"] == "HOLD"
            assert b3["matched_rules"] == ["R-BEN-NEW"]
            assert b3["balance_after"] == 4000
            assert b3["facts"] == {
                "counterparty.confirmed_fraud": False,
                "counterparty.mins_since_beneficiary_add": 5,
            }

            # seq=4: ANALYST_VERDICT FRAUD on seq=3 -> releases 1000 back to A-1 AND marks X-BAD confirmed fraud
            r4 = await client.post(
                "/decide",
                json={
                    "session_id": "S-E2E-1",
                    "seq": 4,
                    "type": "ANALYST_VERDICT",
                    "ts": _ts("22:12:00"),
                    "received_at": _ts("22:12:01"),
                    "ref_seq": 3,
                    "verdict": "FRAUD",
                },
            )
            assert r4.status_code == 200

            # seq=5: Different customer C-2 (A-2) transfers to X-BAD -> DECLINE + FREEZE
            r5 = await client.post(
                "/decide",
                json={
                    "session_id": "S-E2E-1",
                    "seq": 5,
                    "type": "TRANSFER",
                    "ts": _ts("22:15:00"),
                    "received_at": _ts("22:15:01"),
                    "customer": _cust("C-2"),
                    "account_id": "A-2",
                    "amount": 500,
                    "rail": "NPSB",
                    "device_id": "D-2",
                    "geo": "Dhaka",
                    "counterparty": {"account_id": "X-BAD", "bank": "DBBL", "name": "Bad", "first_seen": None},
                },
            )
            assert r5.status_code == 200
            b5 = r5.json()
            assert b5["decision"] == "DECLINE"
            assert b5["reason_codes"] == ["MULE_ACTIVITY"]
            assert b5["matched_rules"] == ["R-FRAUD-PAYEE"]
            assert b5["actions"] == [{"type": "FREEZE", "account_id": "A-2"}]
            assert b5["balance_after"] == 5000

            # seq=6: Money-in to frozen A-2 still credits
            r6 = await client.post(
                "/decide",
                json={
                    "session_id": "S-E2E-1",
                    "seq": 6,
                    "type": "SALARY_CREDIT",
                    "ts": _ts("22:16:00"),
                    "received_at": _ts("22:16:01"),
                    "customer": _cust("C-2"),
                    "account_id": "A-2",
                    "amount": 300,
                    "source": "Corp",
                },
            )
            assert r6.status_code == 200
            assert r6.json()["balance_after"] == 5300

            # seq=7: Money-out on frozen A-2 declines with ACCOUNT_FROZEN
            r7 = await client.post(
                "/decide",
                json={
                    "session_id": "S-E2E-1",
                    "seq": 7,
                    "type": "BILL_PAY",
                    "ts": _ts("22:17:00"),
                    "received_at": _ts("22:17:01"),
                    "customer": _cust("C-2"),
                    "account_id": "A-2",
                    "amount": 100,
                    "biller_category": "GAS",
                },
            )
            assert r7.status_code == 200
            assert r7.json()["decision"] == "DECLINE"
            assert r7.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
            assert r7.json()["balance_after"] == 5300
        reset_sessions()

    asyncio.run(run())


def test_e2e_undefined_window_bangla_contains_and_bool_trap() -> None:
    async def run() -> None:
        reset_sessions()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/decide",
                json={
                    "session_id": "S-E2E-2",
                    "seq": 1,
                    "type": "SESSION_START",
                    "ts": _ts("22:00:00"),
                    "received_at": _ts("22:00:00"),
                    "config": {
                        "night_start": _ts("22:00:00"),
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 2,
                        "gap_timeout_ms": 500,
                        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 5000}],
                        "rules": {
                            "version": "R-1",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [
                                {
                                    "id": "R-BOOL",
                                    "priority": 1,
                                    "enabled": True,
                                    "text": "If the payee is new equals the number 1, then decline it as account takeover, and don't check any further rules.",
                                },
                                {
                                    "id": "R-UNDEF",
                                    "priority": 2,
                                    "enabled": True,
                                    "text": "If the number of outgoing payments from the same account in the 45 minutes before this event is 0 or more, then decline it as mule activity, and don't check any further rules.",
                                },
                                {
                                    "id": "R-BANGLA",
                                    "priority": 3,
                                    "enabled": True,
                                    "text": 'If the memo contains any of these, ignoring case: "ধন", "BONUS", hold it for the analysts as a social engineering scam, and keep checking the rest.',
                                },
                            ],
                        },
                    },
                },
            )

            # seq=2: Bangla memo matches R-BANGLA; R-BOOL false (bool != int); R-UNDEF false (45m undefined -> None)
            r2 = await client.post(
                "/decide",
                json={
                    "session_id": "S-E2E-2",
                    "seq": 2,
                    "type": "TRANSFER",
                    "ts": _ts("22:05:00"),
                    "received_at": _ts("22:05:01"),
                    "customer": _cust("C-1"),
                    "account_id": "A-1",
                    "amount": 200,
                    "rail": "NPSB",
                    "device_id": "D-1",
                    "geo": "Dhaka",
                    "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Test", "first_seen": None},
                    "memo": "আমার ধন",
                },
            )
            assert r2.status_code == 200
            b2 = r2.json()
            assert b2["decision"] == "HOLD"
            assert b2["matched_rules"] == ["R-BANGLA"]
            assert b2["facts"]["counterparty.is_new"] is True
            assert all(v is None for k, v in b2["facts"].items() if k != "counterparty.is_new")
        reset_sessions()

    asyncio.run(run())


def test_e2e_concurrent_20_requests_rush_hour_balance_integrity() -> None:
    async def run() -> None:
        reset_sessions()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/decide",
                json={
                    "session_id": "S-RUSH",
                    "seq": 1,
                    "type": "SESSION_START",
                    "ts": _ts("22:00:00"),
                    "received_at": _ts("22:00:00"),
                    "config": {
                        "night_start": _ts("22:00:00"),
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 2,
                        "gap_timeout_ms": 1000,
                        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 500}],
                        "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
                    },
                },
            )

            seqs = list(range(2, 22))
            random.Random(7).shuffle(seqs)

            async def send_bill(seq: int):
                return seq, await client.post(
                    "/decide",
                    json={
                        "session_id": "S-RUSH",
                        "seq": seq,
                        "type": "BILL_PAY",
                        "ts": f"2026-12-10T22:{seq:02d}:00+06:00",
                        "received_at": f"2026-12-10T22:{seq:02d}:01+06:00",
                        "customer": _cust("C-1"),
                        "account_id": "A-1",
                        "amount": 100,
                        "biller_category": "ELECTRICITY",
                    },
                )

            results = dict(await asyncio.gather(*(send_bill(s) for s in seqs)))
            for seq in range(2, 7):
                assert results[seq].status_code == 200
                assert results[seq].json()["decision"] == "APPROVE"
                assert results[seq].json()["balance_after"] == 500 - (seq - 1) * 100
            for seq in range(7, 22):
                assert results[seq].status_code == 200
                assert results[seq].json()["decision"] == "DECLINE"
                assert results[seq].json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
                assert results[seq].json()["balance_after"] == 0
        reset_sessions()

    asyncio.run(run())
