import asyncio

from app.engine import process_event
from app.session import SessionState, get_or_create_session, reset_sessions


def _make_session(
    accounts: list[dict] | None = None,
    hold_capacity_per_hour: int = 2,
) -> SessionState:
    reset_sessions()
    s = get_or_create_session("S-LEDGER")
    if accounts is None:
        accounts = [
            {"account_id": "A-1", "customer_id": "C-1", "balance": 1000},
            {"account_id": "A-2", "customer_id": "C-2", "balance": 500},
        ]
    s.init_from_config(
        {
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": 1500,
            "accounts": accounts,
        }
    )
    return s


def test_money_in_credits_even_when_frozen() -> None:
    async def run() -> None:
        s = _make_session()
        s.frozen_accounts.add("A-1")

        status, body = await process_event(
            s,
            {
                "seq": 2,
                "type": "SALARY_CREDIT",
                "ts": "2026-12-10T22:10:00+06:00",
                "account_id": "A-1",
                "amount": 250,
            },
        )
        assert status == 200
        assert body["decision"] == "APPROVE"
        assert body["reason_codes"] == ["NONE"]
        assert body["balance_after"] == 1250
        assert body["explanation"]

        status2, body2 = await process_event(
            s,
            {
                "seq": 3,
                "type": "TRANSFER",
                "ts": "2026-12-10T22:11:00+06:00",
                "account_id": "A-1",
                "amount": 100,
                "rail": "NPSB",
                "counterparty": {"account_id": "X-1", "first_seen": None},
            },
        )
        assert status2 == 200
        assert body2["decision"] == "DECLINE"
        assert body2["reason_codes"] == ["ACCOUNT_FROZEN"]
        assert body2["balance_after"] == 1250
        reset_sessions()

    asyncio.run(run())


def test_insufficient_funds_and_exact_balance_allowed() -> None:
    async def run() -> None:
        s = _make_session()
        st1, b1 = await process_event(
            s,
            {
                "seq": 2,
                "type": "BILL_PAY",
                "ts": "2026-12-10T22:10:00+06:00",
                "account_id": "A-1",
                "amount": 1001,
            },
        )
        assert st1 == 200
        assert b1["decision"] == "DECLINE"
        assert b1["reason_codes"] == ["INSUFFICIENT_FUNDS"]
        assert b1["balance_after"] == 1000

        st2, b2 = await process_event(
            s,
            {
                "seq": 3,
                "type": "BILL_PAY",
                "ts": "2026-12-10T22:11:00+06:00",
                "account_id": "A-1",
                "amount": 1000,
            },
        )
        assert st2 == 200
        assert b2["decision"] == "APPROVE"
        assert b2["balance_after"] == 0
        reset_sessions()

    asyncio.run(run())


def test_hold_capacity_per_hour_and_never_resets() -> None:
    async def run() -> None:
        s = _make_session(hold_capacity_per_hour=1)

        def always_hold(compiled, ev, history, state):
            return "HOLD", ["ACCOUNT_TAKEOVER"], ["R-1"], False, {"f.x": 1}

        _, b1 = await process_event(
            s,
            {
                "seq": 2,
                "type": "MFS_CASHOUT",
                "ts": "2026-12-10T22:10:00+06:00",
                "account_id": "A-1",
                "amount": 200,
            },
            eval_fn=always_hold,
        )
        assert b1["decision"] == "HOLD"
        assert b1["balance_after"] == 800

        # Resolve hold — capacity for hour 22 must NOT come back
        await process_event(
            s,
            {
                "seq": 3,
                "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T22:15:00+06:00",
                "ref_seq": 2,
                "verdict": "FRAUD",
            },
        )
        assert s.balances["A-1"] == 1000

        _, b2 = await process_event(
            s,
            {
                "seq": 4,
                "type": "MFS_CASHOUT",
                "ts": "2026-12-10T22:20:00+06:00",
                "account_id": "A-1",
                "amount": 200,
            },
            eval_fn=always_hold,
        )
        assert b2["decision"] == "APPROVE"
        assert b2["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert b2["matched_rules"] == ["R-1"]
        assert b2["balance_after"] == 800

        # Next Dhaka hour (23:xx) has fresh capacity
        _, b3 = await process_event(
            s,
            {
                "seq": 5,
                "type": "MFS_CASHOUT",
                "ts": "2026-12-10T23:01:00+06:00",
                "account_id": "A-1",
                "amount": 100,
            },
            eval_fn=always_hold,
        )
        assert b3["decision"] == "HOLD"
        assert b3["balance_after"] == 700
        reset_sessions()

    asyncio.run(run())


def test_internal_transfer_and_verdicts() -> None:
    async def run() -> None:
        s = _make_session()

        def hold_eval(compiled, ev, history, state):
            return "HOLD", ["MULE_ACTIVITY"], ["R-MULE"], False, {}

        # Approved INTERNAL transfer credits receiver immediately
        _, b1 = await process_event(
            s,
            {
                "seq": 2,
                "type": "TRANSFER",
                "ts": "2026-12-10T22:10:00+06:00",
                "account_id": "A-1",
                "amount": 100,
                "rail": "INTERNAL",
                "counterparty": {"account_id": "A-2", "first_seen": None},
            },
        )
        assert b1["decision"] == "APPROVE"
        assert s.balances["A-1"] == 900
        assert s.balances["A-2"] == 600

        # Held INTERNAL transfer does NOT credit receiver until LEGIT
        _, b2 = await process_event(
            s,
            {
                "seq": 3,
                "type": "TRANSFER",
                "ts": "2026-12-10T22:11:00+06:00",
                "account_id": "A-1",
                "amount": 150,
                "rail": "INTERNAL",
                "counterparty": {"account_id": "A-2", "first_seen": None},
            },
            eval_fn=hold_eval,
        )
        assert b2["decision"] == "HOLD"
        assert s.balances["A-1"] == 750
        assert s.balances["A-2"] == 600

        await process_event(
            s,
            {
                "seq": 4,
                "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T22:12:00+06:00",
                "ref_seq": 3,
                "verdict": "LEGIT",
            },
        )
        assert s.balances["A-1"] == 750
        assert s.balances["A-2"] == 750

        # Repeated verdict has no effect
        await process_event(
            s,
            {
                "seq": 5,
                "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T22:13:00+06:00",
                "ref_seq": 3,
                "verdict": "FRAUD",
            },
        )
        assert s.balances["A-1"] == 750
        assert s.balances["A-2"] == 750
        # FRAUD verdict on a TRANSFER still marks payee confirmed_fraud
        assert "A-2" in s.confirmed_fraud_payees
        reset_sessions()

    asyncio.run(run())


def test_freeze_action_and_compile_failure_fallback() -> None:
    async def run() -> None:
        s = _make_session()

        async def broken_compile(payload):
            raise RuntimeError("boom")

        st, body = await process_event(
            s,
            {
                "seq": 1,
                "type": "SESSION_START",
                "ts": "2026-12-10T22:00:00+06:00",
                "config": {
                    "hold_capacity_per_hour": 1,
                    "gap_timeout_ms": 1500,
                    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 500}],
                    "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
                },
            },
            compile_fn=broken_compile,
        )
        assert st == 200
        assert body["decision"] == "ACK"
        assert s.live_ruleset["rules"] == []

        def decline_freeze(compiled, ev, history, state):
            return "DECLINE", ["ACCOUNT_TAKEOVER"], ["R-F"], True, {}

        _, b2 = await process_event(
            s,
            {
                "seq": 2,
                "type": "CARD_TXN",
                "ts": "2026-12-10T22:05:00+06:00",
                "account_id": "A-1",
                "amount": 100,
            },
            eval_fn=decline_freeze,
        )
        assert b2["decision"] == "DECLINE"
        assert b2["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        assert "A-1" in s.frozen_accounts
        reset_sessions()

    asyncio.run(run())
