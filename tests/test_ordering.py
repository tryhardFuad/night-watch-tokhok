import asyncio
import random

import httpx

from app.main import app
from app.session import (
    SessionState,
    get_or_create_session,
    reset_sessions,
    submit_event,
)


def _ev(session_id: str, seq: int, **extra) -> dict:
    base = {
        "session_id": session_id,
        "seq": seq,
        "type": "LOGIN",
        "ts": f"2026-12-10T22:{seq:02d}:00+06:00",
        "received_at": f"2026-12-10T22:{seq:02d}:05+06:00",
    }
    base.update(extra)
    return base


def test_ooo_wave_processes_in_seq_order() -> None:
    async def run() -> None:
        reset_sessions()
        s = get_or_create_session("S-1")
        s.init_from_config({"gap_timeout_ms": 500, "accounts": []})
        s.next_seq = 3
        order: list[int] = []

        async def proc(state: SessionState, ev: dict) -> tuple[int, dict]:
            order.append(ev["seq"])
            return 200, {"seq": ev["seq"]}

        t4 = asyncio.create_task(submit_event(s, _ev("S-1", 4), proc))
        await asyncio.sleep(0.02)
        assert order == []
        t3 = asyncio.create_task(submit_event(s, _ev("S-1", 3), proc))

        r4, r3 = await asyncio.gather(t4, t3)
        assert order == [3, 4]
        assert r3 == (200, {"seq": 3})
        assert r4 == (200, {"seq": 4})
        reset_sessions()

    asyncio.run(run())


def test_gap_timeout_skips_missing_and_returns_stale_seq() -> None:
    async def run() -> None:
        reset_sessions()
        s = get_or_create_session("S-2")
        s.init_from_config({"gap_timeout_ms": 50, "accounts": []})
        s.next_seq = 2
        order: list[int] = []

        async def proc(state: SessionState, ev: dict) -> tuple[int, dict]:
            order.append(ev["seq"])
            return 200, {"seq": ev["seq"]}

        t3 = asyncio.create_task(submit_event(s, _ev("S-2", 3), proc))
        t4 = asyncio.create_task(submit_event(s, _ev("S-2", 4), proc))
        r3, r4 = await asyncio.gather(t3, t4)

        assert order == [3, 4]
        assert r3 == (200, {"seq": 3})
        assert r4 == (200, {"seq": 4})

        late = await submit_event(s, _ev("S-2", 2), proc)
        assert late == (409, {"error": "STALE_SEQ"})
        reset_sessions()

    asyncio.run(run())


def test_duplicate_ignores_received_at_and_detects_mismatch() -> None:
    async def run() -> None:
        reset_sessions()
        s = get_or_create_session("S-3")
        s.init_from_config({"gap_timeout_ms": 200, "accounts": []})
        calls = 0

        async def proc(state: SessionState, ev: dict) -> tuple[int, dict]:
            nonlocal calls
            calls += 1
            return 200, {"decision": "ACK", "calls": calls}

        ev1 = _ev("S-3", 1, received_at="2026-12-10T22:01:05+06:00")
        ev1_dup = _ev("S-3", 1, received_at="2026-12-10T22:09:59+06:00")
        ev1_diff = _ev("S-3", 1, type="SIM_SWAP")

        assert await submit_event(s, ev1, proc) == (200, {"decision": "ACK", "calls": 1})
        assert await submit_event(s, ev1_dup, proc) == (200, {"decision": "ACK", "calls": 1})
        assert calls == 1
        assert await submit_event(s, ev1_diff, proc) == (409, {"error": "PAYLOAD_MISMATCH"})
        reset_sessions()

    asyncio.run(run())


def test_inflight_duplicate_during_async_compile() -> None:
    async def run() -> None:
        reset_sessions()
        s = get_or_create_session("S-4")
        s.init_from_config({"gap_timeout_ms": 200, "accounts": []})
        calls = 0

        async def proc(state: SessionState, ev: dict) -> tuple[int, dict]:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.05)
            return 200, {"seq": ev["seq"]}

        t1 = asyncio.create_task(submit_event(s, _ev("S-4", 1), proc))
        await asyncio.sleep(0.01)
        t1_dup = asyncio.create_task(
            submit_event(s, _ev("S-4", 1, received_at="2026-12-10T22:59:00+06:00"), proc)
        )
        t1_diff = asyncio.create_task(
            submit_event(s, _ev("S-4", 1, type="SIM_SWAP"), proc)
        )

        r1, r1_dup, r1_diff = await asyncio.gather(t1, t1_dup, t1_diff)
        assert calls == 1
        assert r1 == (200, {"seq": 1})
        assert r1_dup == (200, {"seq": 1})
        assert r1_diff == (409, {"error": "PAYLOAD_MISMATCH"})
        reset_sessions()

    asyncio.run(run())


def test_concurrent_30_requests_strict_seq_order() -> None:
    async def run() -> None:
        reset_sessions()
        s = get_or_create_session("S-5")
        s.init_from_config({"gap_timeout_ms": 500, "accounts": []})
        processed: list[int] = []

        async def proc(state: SessionState, ev: dict) -> tuple[int, dict]:
            processed.append(ev["seq"])
            return 200, {"seq": ev["seq"]}

        seqs = list(range(1, 31))
        random.Random(42).shuffle(seqs)
        results = await asyncio.gather(
            *(submit_event(s, _ev("S-5", i), proc) for i in seqs)
        )
        assert processed == list(range(1, 31))
        assert [r[1]["seq"] for r in results] == seqs
        reset_sessions()

    asyncio.run(run())


def test_sessions_are_isolated() -> None:
    async def run() -> None:
        reset_sessions()
        s1 = get_or_create_session("S-A")
        s2 = get_or_create_session("S-B")
        s1.init_from_config({"gap_timeout_ms": 200, "accounts": [{"account_id": "A-1", "balance": 100}]})
        s2.init_from_config({"gap_timeout_ms": 200, "accounts": [{"account_id": "A-1", "balance": 999}]})

        async def proc(state: SessionState, ev: dict) -> tuple[int, dict]:
            return 200, {"bal": state.balances["A-1"]}

        r1 = await submit_event(s1, _ev("S-A", 1), proc)
        r2 = await submit_event(s2, _ev("S-B", 1), proc)
        assert r1 == (200, {"bal": 100})
        assert r2 == (200, {"bal": 999})
        reset_sessions()

    asyncio.run(run())


def test_gap_timeout_does_not_reset_and_skips_multiple_missing() -> None:
    async def run() -> None:
        reset_sessions()
        s = get_or_create_session("S-GAP")
        s.init_from_config({"gap_timeout_ms": 60, "accounts": []})
        s.next_seq = 2
        order: list[int] = []

        async def proc(state: SessionState, ev: dict) -> tuple[int, dict]:
            order.append(ev["seq"])
            return 200, {"seq": ev["seq"]}

        t5 = asyncio.create_task(submit_event(s, _ev("S-GAP", 5), proc))
        await asyncio.sleep(0.035)
        t6 = asyncio.create_task(submit_event(s, _ev("S-GAP", 6), proc))
        r5, r6 = await asyncio.gather(t5, t6)

        assert order == [5, 6]
        assert r5 == (200, {"seq": 5})
        assert r6 == (200, {"seq": 6})
        for missing in (2, 3, 4):
            assert await submit_event(s, _ev("S-GAP", missing), proc) == (
                409,
                {"error": "STALE_SEQ"},
            )
        reset_sessions()

    asyncio.run(run())


def test_duplicate_after_rules_update_returns_original_response() -> None:
    async def run() -> None:
        reset_sessions()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r1 = await client.post(
                "/decide",
                json={
                    "session_id": "S-DUP-R",
                    "seq": 1,
                    "type": "SESSION_START",
                    "ts": "2026-12-10T22:00:00+06:00",
                    "received_at": "2026-12-10T22:00:00+06:00",
                    "config": {
                        "night_start": "2026-12-10T22:00:00+06:00",
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 2,
                        "gap_timeout_ms": 500,
                        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 500}],
                        "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
                    },
                },
            )
            assert r1.status_code == 200

            tx = {
                "session_id": "S-DUP-R",
                "seq": 2,
                "type": "BILL_PAY",
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:01+06:00",
                "customer": {
                    "id": "C-1",
                    "segment": "GENERAL",
                    "age_band": "26-35",
                    "account_age_days": 100,
                    "last_active_days": 1,
                    "avg_monthly_out": 1000,
                    "home_geo": "Dhaka",
                },
                "account_id": "A-1",
                "amount": 100,
                "biller_category": "ELECTRICITY",
            }
            r2 = await client.post("/decide", json=tx)
            assert r2.status_code == 200
            first_body = r2.json()
            assert first_body["balance_after"] == 400

            r3 = await client.post(
                "/decide",
                json={
                    "session_id": "S-DUP-R",
                    "seq": 3,
                    "type": "RULES_UPDATE",
                    "ts": "2026-12-10T22:02:00+06:00",
                    "received_at": "2026-12-10T22:02:00+06:00",
                    "rules": {"version": "R-2", "default": {"decision": "DECLINE", "reason": "NONE"}, "rules": []},
                },
            )
            assert r3.status_code == 200

            tx_dup = dict(tx, received_at="2026-12-10T22:05:00+06:00")
            r2_dup = await client.post("/decide", json=tx_dup)
            assert r2_dup.status_code == 200
            assert r2_dup.json() == first_body
        reset_sessions()

    asyncio.run(run())


def test_http_decide_e2e_ooo_unknown_session_and_mismatch() -> None:
    async def run() -> None:
        reset_sessions()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            unknown = await client.post("/decide", json=_ev("NO-SUCH", 2))
            assert unknown.status_code == 400
            assert unknown.json() == {"error": "UNKNOWN_SESSION"}

            start = await client.post(
                "/decide",
                json={
                    "session_id": "S-HTTP",
                    "seq": 1,
                    "type": "SESSION_START",
                    "ts": "2026-12-10T22:00:00+06:00",
                    "received_at": "2026-12-10T22:00:00+06:00",
                    "config": {
                        "night_start": "2026-12-10T22:00:00+06:00",
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 2,
                        "gap_timeout_ms": 500,
                        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100}],
                        "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
                    },
                },
            )
            assert start.status_code == 200

            customer = {
                "id": "C-1",
                "segment": "GENERAL",
                "age_band": "26-35",
                "account_age_days": 100,
                "last_active_days": 1,
                "avg_monthly_out": 1000,
                "home_geo": "Dhaka",
            }

            # seq=3 needs 250 (more than 100), funded by seq=2 SALARY_CREDIT of 200
            t3 = asyncio.create_task(
                client.post(
                    "/decide",
                    json={
                        "session_id": "S-HTTP",
                        "seq": 3,
                        "type": "BILL_PAY",
                        "ts": "2026-12-10T22:02:00+06:00",
                        "received_at": "2026-12-10T22:02:01+06:00",
                        "customer": customer,
                        "account_id": "A-1",
                        "amount": 250,
                        "biller_category": "ELECTRICITY",
                    },
                )
            )
            await asyncio.sleep(0.02)
            t2 = asyncio.create_task(
                client.post(
                    "/decide",
                    json={
                        "session_id": "S-HTTP",
                        "seq": 2,
                        "type": "SALARY_CREDIT",
                        "ts": "2026-12-10T22:01:00+06:00",
                        "received_at": "2026-12-10T22:01:05+06:00",
                        "customer": customer,
                        "account_id": "A-1",
                        "amount": 200,
                        "source": "ACME Corp",
                    },
                )
            )
            r3, r2 = await asyncio.gather(t3, t2)
            assert r2.status_code == 200
            assert r2.json()["balance_after"] == 300
            assert r3.status_code == 200
            assert r3.json()["decision"] == "APPROVE"
            assert r3.json()["balance_after"] == 50

            mismatch = await client.post(
                "/decide",
                json={
                    "session_id": "S-HTTP",
                    "seq": 3,
                    "type": "BILL_PAY",
                    "ts": "2026-12-10T22:02:00+06:00",
                    "received_at": "2026-12-10T22:02:01+06:00",
                    "customer": customer,
                    "account_id": "A-1",
                    "amount": 999,
                    "biller_category": "ELECTRICITY",
                },
            )
            assert mismatch.status_code == 409
            assert mismatch.json() == {"error": "PAYLOAD_MISMATCH"}
        reset_sessions()

    asyncio.run(run())
