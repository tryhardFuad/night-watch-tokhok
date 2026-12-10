from typing import Any, Awaitable, Callable

from app.session import SessionState

MONEY_IN_TYPES = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}

ACK_BODY = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}

CompileFn = Callable[[dict], Awaitable[dict]]
EvalFn = Callable[[dict, dict, list[dict], dict], tuple[str, list[str], list[str], bool, dict[str, Any]]]


def _default_eval(
    compiled: dict, event: dict, history: list[dict], state: dict
) -> tuple[str, list[str], list[str], bool, dict[str, Any]]:
    default = compiled.get("default", {})
    decision = default.get("decision", "APPROVE")
    reason = default.get("reason", "NONE")
    return decision, [reason], [], False, {}


async def _default_compile(rules_payload: dict) -> dict:
    return {
        "version": rules_payload.get("version", ""),
        "default": rules_payload.get("default", {"decision": "APPROVE", "reason": "NONE"}),
        "rules": [],
    }


def _apply_analyst_verdict(session: SessionState, event: dict) -> None:
    ref_seq = event["ref_seq"]
    verdict = event["verdict"]

    hold = session.holds.get(ref_seq)
    if hold is not None and hold["open"]:
        hold["open"] = False
        if verdict == "FRAUD":
            session.balances[hold["account_id"]] += hold["amount"]
        elif verdict == "LEGIT" and hold["receiver"] is not None:
            session.balances[hold["receiver"]] += hold["amount"]

    if verdict == "FRAUD":
        for past in session.history:
            if past["seq"] == ref_seq and past["type"] == "TRANSFER":
                payee = past["counterparty"]["account_id"]
                session.confirmed_fraud_payees.add(payee)
                break


def _process_money_in(session: SessionState, event: dict) -> tuple[int, dict]:
    account_id = event["account_id"]
    amount = event["amount"]
    session.balances[account_id] += amount
    session.history.append(event)
    return 200, {
        "decision": "APPROVE",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
        "balance_after": session.balances[account_id],
        "explanation": f"APPROVE: credited {amount} via {event['type']}.",
    }


def _process_money_out(
    session: SessionState, event: dict, eval_fn: EvalFn
) -> tuple[int, dict]:
    account_id = event["account_id"]
    amount = event["amount"]

    if account_id in session.frozen_accounts:
        session.history.append(event)
        return 200, {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_FROZEN"],
            "matched_rules": [],
            "actions": [],
            "balance_after": session.balances[account_id],
            "explanation": f"DECLINE: account {account_id} is frozen.",
        }

    if session.balances[account_id] < amount:
        session.history.append(event)
        return 200, {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": session.balances[account_id],
            "explanation": f"DECLINE: insufficient funds on {account_id}.",
        }

    state_view = {
        "balances": session.balances,
        "confirmed_fraud_payees": session.confirmed_fraud_payees,
    }
    decision, reason_codes, matched_rules, should_freeze, facts = eval_fn(
        session.live_ruleset, event, session.history, state_view
    )

    hour_bucket = event["ts"][:13]
    capacity = session.config.get("hold_capacity_per_hour", 0)
    if decision == "HOLD":
        if session.hour_hold_counts.get(hour_bucket, 0) >= capacity:
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
        else:
            session.hour_hold_counts[hour_bucket] = (
                session.hour_hold_counts.get(hour_bucket, 0) + 1
            )

    actions: list[dict] = []
    if decision == "DECLINE" and should_freeze:
        actions = [{"type": "FREEZE", "account_id": account_id}]
        session.frozen_accounts.add(account_id)

    if decision == "APPROVE":
        session.balances[account_id] -= amount
        if event["type"] == "TRANSFER" and event.get("rail") == "INTERNAL":
            receiver = event["counterparty"]["account_id"]
            session.balances[receiver] += amount
    elif decision == "HOLD":
        session.balances[account_id] -= amount
        receiver = (
            event["counterparty"]["account_id"]
            if event["type"] == "TRANSFER" and event.get("rail") == "INTERNAL"
            else None
        )
        session.holds[event["seq"]] = {
            "account_id": account_id,
            "amount": amount,
            "receiver": receiver,
            "open": True,
        }

    session.history.append(event)
    reasons_str = ", ".join(reason_codes)
    rules_str = ", ".join(matched_rules) if matched_rules else "default"
    return 200, {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": session.balances[account_id],
        "facts": facts,
        "explanation": f"{decision} by {rules_str} ({reasons_str}).",
    }


async def process_event(
    session: SessionState,
    event: dict,
    compile_fn: CompileFn = _default_compile,
    eval_fn: EvalFn = _default_eval,
) -> tuple[int, dict]:
    """Process one validated, in-order event for a session."""
    ev_type = event["type"]

    if ev_type == "SESSION_START":
        session.init_from_config(event["config"])
        rules_payload = event["config"].get("rules", {})
        try:
            session.live_ruleset = await compile_fn(rules_payload)
        except Exception:
            session.live_ruleset = {
                "version": rules_payload.get("version", ""),
                "default": rules_payload.get("default", {"decision": "APPROVE", "reason": "NONE"}),
                "rules": [],
            }
        session.history.append(event)
        return 200, dict(ACK_BODY)

    if ev_type == "RULES_UPDATE":
        rules_payload = event.get("rules", {})
        try:
            compiled = await compile_fn(rules_payload)
            if compiled is not None:
                session.live_ruleset = compiled
        except Exception:
            pass
        session.history.append(event)
        return 200, dict(ACK_BODY)

    if ev_type == "ANALYST_VERDICT":
        _apply_analyst_verdict(session, event)
        session.history.append(event)
        return 200, dict(ACK_BODY)

    if ev_type in MONEY_IN_TYPES:
        return _process_money_in(session, event)

    if ev_type in MONEY_OUT_TYPES:
        return _process_money_out(session, event, eval_fn)

    session.history.append(event)
    return 200, dict(ACK_BODY)
