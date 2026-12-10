from app.features import compute_fact
from app.rules import evaluate_ruleset


def _ts(hhmmss: str) -> str:
    return f"2026-12-10T{hhmmss}+06:00"


def test_window_boundaries_and_current_counts() -> None:
    history = [
        {"seq": 2, "type": "TRANSFER", "ts": _ts("22:00:00"), "account_id": "A-1", "amount": 100, "counterparty": {"account_id": "X-1", "first_seen": None}},
        {"seq": 3, "type": "MFS_CASHOUT", "ts": _ts("22:10:00"), "account_id": "A-1", "amount": 200, "agent_id": "AG-1"},
        {"seq": 4, "type": "MFS_CASHOUT", "ts": _ts("22:15:00"), "account_id": "A-1", "amount": 300, "agent_id": "AG-2"},
    ]
    cur = {
        "seq": 5,
        "type": "MFS_CASHOUT",
        "ts": _ts("22:30:00"),
        "account_id": "A-1",
        "amount": 50,
        "agent_id": "AG-3",
    }
    # 30m window from 22:30:00 is [22:00:00, 22:30:00], both ends included
    assert compute_fact("f.out_count_30m", cur, history, {}) == 3
    assert compute_fact("f.out_sum_30m", cur, history, {}) == 600
    assert compute_fact("f.out_sum_30m_inc", cur, history, {}) == 650
    # f.agents_90m includes current event
    assert compute_fact("f.agents_90m", cur, history, {}) == 3
    # Undefined window -> missing (None)
    assert compute_fact("f.out_count_45m", cur, history, {}) is None


def test_strict_types_operators_and_facts_union() -> None:
    compiled = {
        "version": "R-TEST",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-BOOL-TRAP",
                "priority": 5,
                "enabled": True,
                "when": {"fact": "counterparty.is_new", "op": "eq", "value": 1},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
                "stop": False,
            },
            {
                "id": "R-DISABLED",
                "priority": 6,
                "enabled": False,
                "when": {"fact": "f.out_cnt_60m", "op": "gte", "value": 0},
                "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False},
                "stop": False,
            },
            {
                "id": "R-MEMO",
                "priority": 10,
                "enabled": True,
                "when": {
                    "all": [
                        {"fact": "event.memo", "op": "contains_any", "value": ["BONUS"]},
                        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                    ]
                },
                "then": {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False},
                "stop": True,
            },
            {
                "id": "R-AFTER-STOP",
                "priority": 20,
                "enabled": True,
                "when": {"fact": "account.balance", "op": "gte", "value": 0},
                "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False},
                "stop": False,
            },
        ],
    }
    history = [
        {"seq": 2, "type": "SIM_SWAP", "ts": _ts("22:00:00"), "customer": {"id": "C-1"}},
    ]
    event = {
        "seq": 3,
        "type": "TRANSFER",
        "ts": _ts("22:15:30"),
        "account_id": "A-1",
        "amount": 1000,
        "memo": "Invest bonus",
        "customer": {"id": "C-1"},
        "counterparty": {"account_id": "X-1", "first_seen": None},
    }
    state = {"balances": {"A-1": 5000}, "confirmed_fraud_payees": set()}

    decision, reasons, matched, freeze, facts = evaluate_ruleset(compiled, event, history, state)
    assert decision == "HOLD"
    assert reasons == ["SOCIAL_ENGINEERING_SCAM"]
    assert matched == ["R-MEMO"]
    assert freeze is False
    # facts includes all enabled rules' non-event.* facts (even R-AFTER-STOP), excludes disabled R-DISABLED and event.memo
    assert facts == {
        "counterparty.is_new": True,
        "f.mins_since_sim_swap": 15,
        "account.balance": 5000,
    }


def test_p03_night0_seq6_evaluation() -> None:
    compiled_r2 = {
        "version": "R-2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-ATO-02",
                "priority": 10,
                "enabled": True,
                "when": {
                    "all": [
                        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                        {"fact": "counterparty.is_new", "op": "eq", "value": True},
                        {
                            "any": [
                                {"fact": "event.amount", "op": "gte", "value": 50000},
                                {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                            ]
                        },
                    ]
                },
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": True,
            },
            {
                "id": "R-ATO-03",
                "priority": 20,
                "enabled": True,
                "when": {
                    "all": [
                        {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                    ]
                },
                "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
                "stop": False,
            },
        ],
    }
    history = [
        {"seq": 2, "type": "LOGIN", "ts": _ts("22:40:00"), "customer": {"id": "C-113"}, "success": False},
        {"seq": 3, "type": "LOGIN", "ts": _ts("23:03:00"), "customer": {"id": "C-113"}, "success": False},
        {"seq": 4, "type": "SIM_SWAP", "ts": _ts("23:05:00"), "customer": {"id": "C-113"}},
    ]
    seq6 = {
        "seq": 6,
        "type": "TRANSFER",
        "ts": _ts("23:20:00"),
        "customer": {"id": "C-113"},
        "account_id": "A-113",
        "amount": 15000,
        "counterparty": {"account_id": "X-771", "first_seen": None},
    }
    decision, reasons, matched, freeze, facts = evaluate_ruleset(
        compiled_r2, seq6, history, {"balances": {"A-113": 80000}, "confirmed_fraud_payees": set()}
    )
    assert decision == "HOLD"
    assert reasons == ["ACCOUNT_TAKEOVER"]
    assert matched == ["R-ATO-03"]
    assert freeze is False
    assert facts == {
        "f.mins_since_sim_swap": 15,
        "counterparty.is_new": True,
        "f.out_count_10m": 0,
        "f.failed_logins_45m": 2,
    }
