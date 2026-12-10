import json


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


async def handle_request(raw: bytes) -> tuple[int, dict]:
    try:
        payload = json.loads(raw, parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return 400, {"error": "MALFORMED_JSON"}

    if not isinstance(payload, dict):
        return 400, {"error": "MALFORMED_JSON"}

    return 200, {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }
