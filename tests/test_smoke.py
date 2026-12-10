from fastapi.testclient import TestClient

from app.main import app
from app.session import reset_sessions

client = TestClient(app)


def test_health() -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_decide_valid() -> None:
    reset_sessions()
    resp = client.post(
        "/decide",
        json={
            "session_id": "S-SMOKE",
            "seq": 1,
            "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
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
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }
    reset_sessions()


def test_decide_malformed() -> None:
    resp = client.post("/decide", content=b"not json")
    assert resp.status_code == 400
    assert resp.json() == {"error": "MALFORMED_JSON"}
