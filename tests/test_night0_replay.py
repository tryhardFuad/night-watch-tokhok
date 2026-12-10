import asyncio
import json
from pathlib import Path

import httpx

from app.main import app
from app.session import reset_sessions
from app.validate import validate_event

NIGHT_0_PATH = Path(__file__).resolve().parent.parent / "docs" / "Night_Watch_Night_0.json"


def _load_night0() -> dict:
    return json.loads(NIGHT_0_PATH.read_text(encoding="utf-8"))


def test_night0_all_deliveries_pass_validation() -> None:
    data = _load_night0()
    session_exists = False
    accounts: set[str] = set()

    for delivery in data["deliveries"]:
        ev = delivery["event"]
        err = validate_event(ev, session_exists, accounts)
        assert err is None, f"seq={ev.get('seq')} failed validation with {err}"
        if ev["type"] == "SESSION_START":
            session_exists = True
            accounts = {acc["account_id"] for acc in ev["config"]["accounts"]}


def test_night0_replay() -> None:
    async def run() -> None:
        reset_sessions()
        data = _load_night0()
        deliveries = data["deliveries"]
        waves = data.get("waves", [])

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            idx = 0
            while idx < len(deliveries):
                d = deliveries[idx]
                if d["wave"] == "seq":
                    resp = await client.post("/decide", json=d["event"])
                    _assert_delivery_matches(resp, d)
                    idx += 1
                    continue

                # Out-of-order block: send in the order specified by waves[block]
                block_id = d["block"]
                block_deliveries = []
                while idx < len(deliveries) and deliveries[idx].get("block") == block_id:
                    block_deliveries.append(deliveries[idx])
                    idx += 1

                by_seq = {item["event"]["seq"]: item for item in block_deliveries}
                send_order = waves[block_id]["order"]
                tasks = []
                for pos, seq in enumerate(send_order):
                    if pos > 0:
                        await asyncio.sleep(0.02)
                    tasks.append(asyncio.create_task(client.post("/decide", json=by_seq[seq]["event"])))

                responses = await asyncio.gather(*tasks)
                for seq, resp in zip(send_order, responses):
                    _assert_delivery_matches(resp, by_seq[seq])

        reset_sessions()

    asyncio.run(run())


def _assert_delivery_matches(resp: httpx.Response, delivery: dict) -> None:
    assert resp.status_code == delivery["status"]
    actual = resp.json()
    expected = delivery["body"]

    assert actual["decision"] == expected["decision"]
    assert actual["reason_codes"] == expected["reason_codes"]
    assert actual["matched_rules"] == expected["matched_rules"]
    assert actual["actions"] == expected["actions"]

    if "balance_after" in expected:
        assert actual["balance_after"] == expected["balance_after"]
    if "facts" in expected:
        assert actual["facts"] == expected["facts"]
    if "explanation" in expected:
        assert isinstance(actual.get("explanation"), str)
        assert len(actual["explanation"]) > 0
