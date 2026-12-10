from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health() -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_decide_valid() -> None:
    resp = client.post("/decide", json={"a": 1})
    assert resp.status_code == 200
    assert resp.json() == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def test_decide_malformed() -> None:
    resp = client.post("/decide", content=b"not json")
    assert resp.status_code == 400
    assert resp.json() == {"error": "MALFORMED_JSON"}
