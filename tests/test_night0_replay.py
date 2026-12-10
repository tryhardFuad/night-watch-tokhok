import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.main import app
from app.session import reset_sessions

NIGHT0_PATH = Path(__file__).resolve().parent.parent / "docs" / "Night_Watch_Night_0.json"


def _assert_delivery_matches(resp: httpx.Response, expected_status: int, expected_body: dict) -> None:
    assert resp.status_code == expected_status
    actual = resp.json()
    for key in ("decision", "reason_codes", "matched_rules", "actions"):
        assert actual.get(key) == expected_body.get(key), f"Mismatch on {key}: {actual} != {expected_body}"
    if "balance_after" in expected_body:
        assert actual.get("balance_after") == expected_body["balance_after"]
    if "facts" in expected_body:
        assert actual.get("facts") == expected_body["facts"]
    if "explanation" in expected_body:
        assert isinstance(actual.get("explanation"), str) and len(actual["explanation"]) > 0


def test_night0_replay() -> None:
    if not NIGHT0_PATH.exists():
        pytest.skip("docs/Night_Watch_Night_0.json not present")

    data = json.loads(NIGHT0_PATH.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]

    async def run() -> None:
        reset_sessions()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            i = 0
            while i < len(deliveries):
                d = deliveries[i]
                if d.get("wave") == "ooo":
                    block = d.get("block")
                    ooo_group = []
                    while i < len(deliveries) and deliveries[i].get("wave") == "ooo" and deliveries[i].get("block") == block:
                        ooo_group.append(deliveries[i])
                        i += 1
                    # Send in reverse order (4 then 3) to exercise out-of-order buffering
                    send_order = list(reversed(ooo_group))
                    tasks = []
                    for idx, item in enumerate(send_order):
                        if idx > 0:
                            await asyncio.sleep(0.02)
                        tasks.append(asyncio.create_task(client.post("/decide", json=item["event"])))
                    responses = await asyncio.gather(*tasks)
                    for item, resp in zip(send_order, responses):
                        _assert_delivery_matches(resp, item["status"], item["body"])
                else:
                    resp = await client.post("/decide", json=d["event"])
                    _assert_delivery_matches(resp, d["status"], d["body"])
                    i += 1
        reset_sessions()

    asyncio.run(run())
