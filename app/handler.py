import json

from app.engine import _default_compile, _default_eval, process_event
from app.session import SessionState, get_or_create_session, get_session, submit_event

try:
    from app.validate import validate_event
except ImportError:
    validate_event = None

try:
    from app.compiler import compile_ruleset
except ImportError:
    compile_ruleset = _default_compile

try:
    from app.rules import evaluate_ruleset
except ImportError:
    evaluate_ruleset = _default_eval


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


async def _run_event(session: SessionState, event: dict) -> tuple[int, dict]:
    return await process_event(
        session,
        event,
        compile_fn=compile_ruleset,
        eval_fn=evaluate_ruleset,
    )


async def handle_request(raw: bytes) -> tuple[int, dict]:
    try:
        payload = json.loads(raw, parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return 400, {"error": "MALFORMED_JSON"}

    if not isinstance(payload, dict):
        return 400, {"error": "MALFORMED_JSON"}

    if validate_event is None and not {"session_id", "seq", "type"}.issubset(payload):
        return 200, {
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
        }

    session_id = payload.get("session_id")
    existing = get_session(session_id) if isinstance(session_id, str) else None
    accounts = set(existing.balances.keys()) if existing is not None else set()

    if validate_event is not None:
        err = validate_event(payload, existing is not None, accounts)
        if err is not None:
            return 400, {"error": err}

    if payload.get("type") == "SESSION_START":
        session = get_or_create_session(payload["session_id"])
    else:
        if existing is None:
            return 400, {"error": "UNKNOWN_SESSION"}
        session = existing

    return await submit_event(session, payload, _run_event)
