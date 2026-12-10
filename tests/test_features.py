from __future__ import annotations

from app.features import compute_fact
from app.rules import evaluate_ruleset


def _ts(minute: int, second: int = 0, hour: int = 10, day: int = 10, offset: str = "+06:00") -> str:
    return f"2026-12-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}{offset}"


def _transfer(
    seq: int = 1,
    ts: str | None = None,
    account_id: str = "A-1",
    customer_id: str = "C-1",
    amount: int = 500,
    cp_id: str = "CP-1",
    first_seen: str | None = None,
    device_id: str | None = "D-1",
    memo: str | None = None,
    geo: str | None = "BD-13",
    home_geo: str = "BD-13",
    avg_monthly_out: int = 1000,
) -> dict:
    ev: dict = {
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts or _ts(30),
        "account_id": account_id,
        "amount": amount,
        "rail": "NPSB",
        "customer": {
            "id": customer_id,
            "home_geo": home_geo,
            "avg_monthly_out": avg_monthly_out,
        },
        "counterparty": {
            "account_id": cp_id,
            "first_seen": first_seen,
        },
    }
    if device_id is not None:
        ev["device_id"] = device_id
    if memo is not None:
        ev["memo"] = memo
    if geo is not None:
        ev["geo"] = geo
    return ev


def _login(
    seq: int = 1,
    ts: str | None = None,
    customer_id: str = "C-1",
    device_id: str = "D-1",
    success: bool = False,
) -> dict:
    return {
        "seq": seq,
        "type": "LOGIN",
        "ts": ts or _ts(0),
        "customer": {"id": customer_id},
        "device_id": device_id,
        "success": success,
    }


def _cashout(
    seq: int = 1,
    ts: str | None = None,
    account_id: str = "A-1",
    customer_id: str = "C-1",
    amount: int = 200,
    agent_id: str | None = "AG-1",
    device_id: str | None = None,
    memo: str | None = None,
) -> dict:
    ev: dict = {
        "seq": seq,
        "type": "MFS_CASHOUT",
        "ts": ts or _ts(0),
        "account_id": account_id,
        "amount": amount,
        "customer": {"id": customer_id},
    }
    if agent_id is not None:
        ev["agent_id"] = agent_id
    if device_id is not None:
        ev["device_id"] = device_id
    if memo is not None:
        ev["memo"] = memo
    return ev


def _card(
    seq: int = 1,
    ts: str | None = None,
    account_id: str = "A-1",
    card_id: str = "CARD-1",
    amount: int = 100,
) -> dict:
    return {
        "seq": seq,
        "type": "CARD_TXN",
        "ts": ts or _ts(0),
        "account_id": account_id,
        "card_id": card_id,
        "amount": amount,
        "customer": {"id": "C-1", "home_geo": "BD-13", "avg_monthly_out": 500},
    }


def _bill(
    seq: int = 1,
    ts: str | None = None,
    account_id: str = "A-1",
    amount: int = 300,
) -> dict:
    return {
        "seq": seq,
        "type": "BILL_PAY",
        "ts": ts or _ts(0),
        "account_id": account_id,
        "amount": amount,
        "customer": {"id": "C-1", "home_geo": "BD-13", "avg_monthly_out": 500},
    }


# ---------------------------------------------------------------------------
# Counts (past only, current excluded, empty = 0)
# ---------------------------------------------------------------------------

def test_fixed_count_features_and_window_edges() -> None:
    now = _ts(30, 0, hour=11)
    # Boundaries for 20m window: [11:10:00, 11:30:00]
    history = [
        _bill(1, ts=_ts(9, 59, hour=11), account_id="A-1"),   # 20m01s ago -> out
        _bill(2, ts=_ts(10, 0, hour=11), account_id="A-1"),   # exact lower bound -> in
        _bill(3, ts=_ts(30, 0, hour=11), account_id="A-1"),   # exact upper bound (in history) -> in
        _bill(4, ts=_ts(30, 1, hour=11), account_id="A-1"),   # future -> out
        _bill(5, ts=_ts(20, 0, hour=11), account_id="A-2"),   # different account -> out
    ]
    cur_bill = _bill(6, ts=now, account_id="A-1")
    # Current event must NOT count for f.bills_20m
    assert compute_fact("f.bills_20m", cur_bill, history, {}) == 2
    assert compute_fact("f.bills_20m", cur_bill, [], {}) == 0

    # Card counts: 5m, 10m, 15m, 30m + f.small_card_10m
    card_hist = [
        _card(1, ts=_ts(0, 0, hour=11), card_id="CARD-1", amount=50),    # 30m ago
        _card(2, ts=_ts(15, 0, hour=11), card_id="CARD-1", amount=100),  # 15m ago (small)
        _card(3, ts=_ts(20, 0, hour=11), card_id="CARD-1", amount=101),  # 10m ago (not small)
        _card(4, ts=_ts(25, 0, hour=11), card_id="CARD-1", amount=80),   # 5m ago (small)
        _card(5, ts=_ts(28, 0, hour=11), card_id="CARD-2", amount=10),   # other card
    ]
    cur_card = _card(6, ts=now, card_id="CARD-1", amount=50)
    assert compute_fact("f.card_cnt_5m", cur_card, card_hist, {}) == 1
    assert compute_fact("f.card_count_10m", cur_card, card_hist, {}) == 2
    assert compute_fact("f.card_txn_15m", cur_card, card_hist, {}) == 3
    assert compute_fact("f.card_30m", cur_card, card_hist, {}) == 4
    assert compute_fact("f.small_card_10m", cur_card, card_hist, {}) == 1
    # Missing key on current event returns None
    no_card = _transfer(7, ts=now)
    assert compute_fact("f.card_30m", no_card, card_hist, {}) is None

    # MFS cashout counts: f.cash_count_60m (customer.id) vs f.cashouts_10m (account_id)
    cash_hist = [
        _cashout(1, ts=_ts(0, 0, hour=10), account_id="A-OTHER", customer_id="C-1"),
        _cashout(2, ts=_ts(20, 0, hour=11), account_id="A-1", customer_id="C-1"),
        _cashout(3, ts=_ts(25, 0, hour=11), account_id="A-1", customer_id="C-OTHER"),
    ]
    cur_cash = _cashout(4, ts=now, account_id="A-1", customer_id="C-1")
    assert compute_fact("f.cash_count_60m", cur_cash, cash_hist, {}) == 1  # only seq 2 in [10:30, 11:30] for C-1
    assert compute_fact("f.cashouts_10m", cur_cash, cash_hist, {}) == 2    # seq 2 & 3 for A-1

    # f.dev_big_60m: TRANSFER + MFS_CASHOUT, amount >= 10000, key device_id
    dev_hist = [
        _transfer(1, ts=_ts(10, 0, hour=11), amount=10000, device_id="D-1"),
        _cashout(2, ts=_ts(15, 0, hour=11), amount=15000, device_id="D-1"),
        _transfer(3, ts=_ts(20, 0, hour=11), amount=9999, device_id="D-1"),   # below 10000
        _cashout(4, ts=_ts(20, 0, hour=11), amount=20000, device_id=None),   # missing device_id
        _card(5, ts=_ts(20, 0, hour=11), amount=50000),                       # CARD_TXN excluded
    ]
    cur_tr = _transfer(6, ts=now, device_id="D-1", amount=20000)
    assert compute_fact("f.dev_big_60m", cur_tr, dev_hist, {}) == 2
    assert compute_fact("f.dev_big_60m", _transfer(7, ts=now, device_id=None), dev_hist, {}) is None

    # f.dev_fail_30m & f.failed_25m
    login_hist = [
        _login(1, ts=_ts(0, 0, hour=11), customer_id="C-1", device_id="D-1", success=False),   # 30m ago
        _login(2, ts=_ts(5, 0, hour=11), customer_id="C-1", device_id="D-1", success=False),   # 25m ago
        _login(3, ts=_ts(10, 0, hour=11), customer_id="C-1", device_id="D-1", success=True),   # success=True ignored
        _login(4, ts=_ts(15, 0, hour=11), customer_id="C-2", device_id="D-1", success=False),  # other cust, same dev
    ]
    assert compute_fact("f.dev_fail_30m", cur_tr, login_hist, {}) == 3
    assert compute_fact("f.failed_25m", cur_tr, login_hist, {}) == 1


def test_parameterized_count_and_sum_features_and_decoys() -> None:
    now = _ts(0, 0, hour=12)
    history = [
        _login(1, ts=_ts(0, 0, hour=11), customer_id="C-1", success=False),   # 60m
        _login(2, ts=_ts(15, 0, hour=11), customer_id="C-1", success=False),  # 45m
        _login(3, ts=_ts(30, 0, hour=11), customer_id="C-1", success=False),  # 30m
        _login(4, ts=_ts(40, 0, hour=11), customer_id="C-1", success=False),  # 20m
        _transfer(5, ts=_ts(30, 0, hour=10), account_id="A-1", amount=100),   # 90m
        _cashout(6, ts=_ts(0, 0, hour=11), account_id="A-1", amount=200),     # 60m
        _card(7, ts=_ts(30, 0, hour=11), account_id="A-1", amount=300),       # 30m
        _bill(8, ts=_ts(35, 0, hour=11), account_id="A-1", amount=400),       # 25m
        _transfer(9, ts=_ts(40, 0, hour=11), account_id="A-1", amount=500),   # 20m
        _cashout(10, ts=_ts(45, 0, hour=11), account_id="A-1", amount=600),   # 15m
        _bill(11, ts=_ts(50, 0, hour=11), account_id="A-1", amount=700),      # 10m
    ]
    cur = _transfer(12, ts=now, account_id="A-1", customer_id="C-1", amount=999)

    assert compute_fact("f.failed_logins_20m", cur, history, {}) == 1
    assert compute_fact("f.failed_logins_30m", cur, history, {}) == 2
    assert compute_fact("f.failed_logins_45m", cur, history, {}) == 3
    assert compute_fact("f.failed_logins_60m", cur, history, {}) == 4

    assert compute_fact("f.out_count_10m", cur, history, {}) == 1
    assert compute_fact("f.out_count_15m", cur, history, {}) == 2
    assert compute_fact("f.out_count_20m", cur, history, {}) == 3
    assert compute_fact("f.out_count_25m", cur, history, {}) == 4
    assert compute_fact("f.out_count_30m", cur, history, {}) == 5
    assert compute_fact("f.out_cnt_60m", cur, history, {}) == 6

    assert compute_fact("f.out_sum_15m", cur, history, {}) == 1300
    assert compute_fact("f.out_sum_30m", cur, history, {}) == 2500
    assert compute_fact("f.out_sum_30m_inc", cur, history, {}) == 3499
    assert compute_fact("f.out_sum_60m", cur, history, {}) == 2700
    assert compute_fact("f.out_sum_90m", cur, history, {}) == 2800

    # Decoys / undefined features must return None
    for undef in (
        "f.failed_logins_25m",
        "f.failed_logins_020m",
        "f.out_count_45m",
        "f.out_count_60m",
        "f.out_count_010m",
        "f.out_sum_45m",
        "f.out_sum_120m",
        "f.out_sum_015m",
        "f.unknown_feature",
    ):
        assert compute_fact(undef, cur, history, {}) is None


# ---------------------------------------------------------------------------
# Distinct counts, Max, Sums
# ---------------------------------------------------------------------------

def test_distinct_count_features() -> None:
    now = _ts(30, 0, hour=11)
    history = [
        _cashout(1, ts=_ts(0, 0, hour=10), account_id="A-1", agent_id="AG-1"),   # 90m ago
        _cashout(2, ts=_ts(10, 0, hour=11), account_id="A-1", agent_id="AG-1"),  # duplicate agent
        _cashout(3, ts=_ts(15, 0, hour=11), account_id="A-1", agent_id="AG-2"),
        _transfer(4, ts=_ts(0, 0, hour=11), account_id="A-1", cp_id="CP-1", customer_id="C-1", device_id="D-1"),
        _transfer(5, ts=_ts(20, 0, hour=11), account_id="A-2", cp_id="CP-1", customer_id="C-2", device_id="D-1"),
        _login(6, ts=_ts(25, 0, hour=11), customer_id="C-3", device_id="D-1", success=True),
        _login(7, ts=_ts(10, 0, hour=11), customer_id="C-1", device_id="D-2", success=True),
        _login(8, ts=_ts(15, 0, hour=11), customer_id="C-1", device_id="D-3", success=False),
    ]

    # f.agents_90m: current counts = yes
    assert compute_fact("f.agents_90m", _cashout(9, ts=now, account_id="A-1", agent_id="AG-3"), history, {}) == 3
    assert compute_fact("f.agents_90m", _cashout(9, ts=now, account_id="A-1", agent_id=None), history, {}) == 2
    assert compute_fact("f.agents_90m", _cashout(9, ts=now, account_id="A-NONE", agent_id=None), history, {}) == 0

    # Transfer sender distinct counts
    cur_tr = _transfer(10, ts=now, account_id="A-3", cp_id="CP-1", customer_id="C-9", device_id="D-1")
    assert compute_fact("f.cp_senders_30m", cur_tr, history, {}) == 3       # A-1, A-2, A-3 (current counts)
    assert compute_fact("f.senders_15m", cur_tr, history, {}) == 2          # A-2 (20m), A-3 (current counts)
    assert compute_fact("f.senders_to_cp_60m", cur_tr, history, {}) == 3    # A-1, A-2, A-3 (current counts)
    assert compute_fact("f.payers_60m", cur_tr, history, {}) == 2           # A-1, A-2 (current does NOT count)

    # Device / customer distinct counts (current does NOT count)
    assert compute_fact("f.dev_people_60m", cur_tr, history, {}) == 3       # C-1, C-2, C-3 (not C-9)
    # f.devices_60m counts LOGIN only (seq 4 TRANSFER with D-1 excluded) -> D-2, D-3
    assert compute_fact("f.devices_60m", _login(11, ts=now, customer_id="C-1", device_id="D-9"), history, {}) == 2

    # Distinct values of different types differ (e.g., 1 vs "1" vs True)
    mixed_hist = [
        _cashout(1, ts=_ts(10, 0, hour=11), account_id="A-1", agent_id=1),      # type: ignore[arg-type]
        _cashout(2, ts=_ts(15, 0, hour=11), account_id="A-1", agent_id="1"),
        _cashout(3, ts=_ts(20, 0, hour=11), account_id="A-1", agent_id=True),   # type: ignore[arg-type]
    ]
    assert compute_fact("f.agents_90m", _cashout(4, ts=now, account_id="A-1", agent_id=None), mixed_hist, {}) == 3


def test_max_and_special_sum_features() -> None:
    now = _ts(30, 0, hour=12)
    history = [
        _card(1, ts=_ts(30, 0, hour=10), card_id="CARD-1", amount=500),  # 120m ago
        _card(2, ts=_ts(5, 0, hour=12), card_id="CARD-1", amount=250),   # 25m ago
        _cashout(3, ts=_ts(50, 0, hour=11), account_id="A-1", amount=400),  # 40m ago
        _transfer(4, ts=_ts(40, 0, hour=11), account_id="A-1", customer_id="C-1", amount=700, first_seen=None),
        _transfer(5, ts=_ts(45, 0, hour=11), account_id="A-1", customer_id="C-1", amount=800, first_seen="2026-11-01"),
        _login(6, ts=_ts(50, 0, hour=11), customer_id="C-1", success=True),  # no amount -> skipped in sum
    ]

    cur_card = _card(7, ts=now, card_id="CARD-1", amount=900)
    assert compute_fact("f.card_max_120m", cur_card, history, {}) == 900  # current counts
    assert compute_fact("f.card_max_30m", cur_card, history, {}) == 250   # current excluded
    assert compute_fact("f.card_max_30m", _card(8, ts=now, card_id="CARD-NONE", amount=900), history, {}) is None
    assert compute_fact("f.card_max_120m", _card(9, ts=now, card_id="CARD-NONE", amount=900), [], {}) == 900

    cur_cash = _cashout(10, ts=now, account_id="A-1", amount=9999)
    assert compute_fact("f.cash_max_45m", cur_cash, history, {}) == 400
    assert compute_fact("f.cash_max_45m", _cashout(11, ts=now, account_id="A-NONE", amount=100), history, {}) is None

    cur_tr = _transfer(12, ts=now, account_id="A-1", customer_id="C-1", amount=5000)
    assert compute_fact("f.tr_max_60m", cur_tr, history, {}) == 800
    assert compute_fact("f.tr_max_60m", _transfer(13, ts=now, account_id="A-NONE", amount=5000), history, {}) is None

    # f.cust_amt_60m (TRANSFER + LOGIN, customer.id, 60m, current=no)
    assert compute_fact("f.cust_amt_60m", cur_tr, history, {}) == 1500
    assert compute_fact("f.cust_amt_60m", cur_tr, [], {}) == 0

    # f.out_new_sum_90m (TRANSFER with counterparty.first_seen missing or null, account_id, 90m, current=no)
    tr_missing_first_seen = {
        "seq": 14,
        "type": "TRANSFER",
        "ts": _ts(55, 0, hour=11),
        "account_id": "A-1",
        "amount": 300,
        "counterparty": {"account_id": "CP-9"},
    }
    assert compute_fact("f.out_new_sum_90m", cur_tr, history + [tr_missing_first_seen], {}) == 1000


# ---------------------------------------------------------------------------
# Latest value & Minutes since
# ---------------------------------------------------------------------------

def test_latest_value_features() -> None:
    now = _ts(30, 0, hour=12)
    history = [
        _transfer(1, ts=_ts(0, 0, hour=12), account_id="A-1", memo="first"),
        _cashout(2, ts=_ts(10, 0, hour=12), account_id="A-1", memo="cash"),
        _transfer(3, ts=_ts(20, 0, hour=12), account_id="A-1", memo=""),
        {"seq": 4, "type": "PASSWORD_RESET", "ts": _ts(5, 0, hour=12), "customer": {"id": "C-1"}, "method": "SMS"},
        {"seq": 5, "type": "PASSWORD_RESET", "ts": _ts(15, 0, hour=12), "customer": {"id": "C-1"}, "method": "EMAIL"},
        {"seq": 6, "type": "DEVICE_CHANGE", "ts": _ts(12, 0, hour=12), "customer": {"id": "C-1"}, "new_device_id": "D-NEW"},
        # Same timestamp as current: should still be treated as earlier event
        {"seq": 7, "type": "DEVICE_CHANGE", "ts": now, "customer": {"id": "C-1"}, "new_device_id": "D-SAME-TS"},
    ]
    cur = _transfer(8, ts=now, account_id="A-1", customer_id="C-1", memo="cur")

    assert compute_fact("f.last_memo", cur, history, {}) == ""
    assert compute_fact("f.last_out_memo", cur, history, {}) == ""
    assert compute_fact("f.last_reset_method", cur, history, {}) == "EMAIL"
    assert compute_fact("f.new_device", cur, history, {}) == "D-SAME-TS"

    # Latest earlier event lacks memo -> None (even if an older one had memo)
    hist_missing = [
        _transfer(1, ts=_ts(0, 0, hour=12), account_id="A-1", memo="old"),
        _transfer(2, ts=_ts(10, 0, hour=12), account_id="A-1", memo=None),
    ]
    assert compute_fact("f.last_memo", cur, hist_missing, {}) is None
    assert compute_fact("f.last_memo", cur, [], {}) is None


def test_minutes_since_features() -> None:
    now = _ts(30, 30, hour=12)
    history = [
        {"seq": 1, "type": "DEVICE_CHANGE", "ts": _ts(28, 31, hour=12), "customer": {"id": "C-1"}},  # 1m59s -> 1
        _login(2, ts=_ts(25, 0, hour=12), customer_id="C-1", success=False),                          # 5m30s -> 5
        _login(3, ts=_ts(20, 30, hour=12), customer_id="C-1", success=True),                          # 10m00s -> 10
        _bill(4, ts=_ts(0, 30, hour=10), account_id="A-1"),                                           # 150m -> 150 (no window)
        {"seq": 5, "type": "PASSWORD_RESET", "ts": _ts(29, 30, hour=12), "customer": {"id": "C-1"}}, # 1m -> 1
        {"seq": 6, "type": "SIM_SWAP", "ts": _ts(15, 30, hour=12), "customer": {"id": "C-1"}},       # 15m -> 15
    ]
    cur = _transfer(7, ts=now, account_id="A-1", customer_id="C-1")

    assert compute_fact("f.mins_since_device_change", cur, history, {}) == 1
    assert compute_fact("f.mins_since_fail", cur, history, {}) == 5
    assert compute_fact("f.mins_since_login", cur, history, {}) == 10
    assert compute_fact("f.mins_since_out", cur, history, {}) == 150
    assert compute_fact("f.mins_since_reset", cur, history, {}) == 1
    assert compute_fact("f.mins_since_sim_swap", cur, history, {}) == 15

    assert compute_fact("f.mins_since_sim_swap", cur, [], {}) is None


# ---------------------------------------------------------------------------
# Built-in facts & event.*
# ---------------------------------------------------------------------------

def test_builtin_facts_and_event_fields() -> None:
    history = [
        {
            "seq": 1,
            "type": "BENEFICIARY_ADD",
            "ts": _ts(10, 0, hour=10),
            "customer": {"id": "C-1"},
            "beneficiary": {"account_id": "CP-1"},
        },
        {
            "seq": 2,
            "type": "BENEFICIARY_ADD",
            "ts": _ts(20, 0, hour=10),
            "customer": {"id": "C-1"},
            "beneficiary": {"account_id": "CP-OTHER"},
        },
    ]
    state = {
        "balances": {"A-1": 75000},
        "confirmed_fraud_payees": {"CP-BAD"},
    }
    tr = _transfer(
        seq=3,
        ts=_ts(25, 45, hour=10),
        account_id="A-1",
        customer_id="C-1",
        amount=333,
        cp_id="CP-1",
        first_seen="2026-12-03",
        geo="BD-13",
        home_geo="BD-13",
        avg_monthly_out=100,
    )

    assert compute_fact("account.balance", tr, history, state) == 75000
    assert compute_fact("txn.hour", tr, history, state) == 10
    assert compute_fact("txn.geo_is_home", tr, history, state) is True
    assert compute_fact("txn.amount_pct_of_monthly_avg", tr, history, state) == 333
    assert compute_fact("counterparty.is_new", tr, history, state) is False
    assert compute_fact("counterparty.first_seen_days", tr, history, state) == 7
    assert compute_fact("counterparty.confirmed_fraud", tr, history, state) is False
    assert compute_fact("counterparty.mins_since_beneficiary_add", tr, history, state) == 15

    # avg_monthly_out == 0 uses max(1, 0) == 1
    tr_zero_avg = _transfer(seq=4, amount=250, avg_monthly_out=0, first_seen=None, cp_id="CP-BAD", geo="BD-01")
    assert compute_fact("txn.amount_pct_of_monthly_avg", tr_zero_avg, history, state) == 25000
    assert compute_fact("txn.geo_is_home", tr_zero_avg, history, state) is False
    assert compute_fact("counterparty.is_new", tr_zero_avg, history, state) is True
    assert compute_fact("counterparty.first_seen_days", tr_zero_avg, history, state) is None
    assert compute_fact("counterparty.confirmed_fraud", tr_zero_avg, history, state) is True
    assert compute_fact("counterparty.mins_since_beneficiary_add", tr_zero_avg, history, state) is None

    # CARD_TXN has no geo -> txn.geo_is_home is None; TRANSFER-only facts are None on CARD_TXN
    card_ev = _card(seq=5, ts=_ts(0, 0, hour=23, offset="+06:00"))
    assert compute_fact("txn.hour", card_ev, history, state) == 23
    assert compute_fact("txn.geo_is_home", card_ev, history, state) is None
    assert compute_fact("counterparty.is_new", card_ev, history, state) is None
    assert compute_fact("counterparty.confirmed_fraud", card_ev, history, state) is None

    # Non-money-out event -> all money-out built-ins return None
    login_ev = _login(seq=6, ts=_ts(0, 0, hour=10))
    assert compute_fact("account.balance", login_ev, history, state) is None
    assert compute_fact("txn.hour", login_ev, history, state) is None
    assert compute_fact("txn.amount_pct_of_monthly_avg", login_ev, history, state) is None

    # counterparty=None on malformed event should safely return None
    bad_tr = {"type": "TRANSFER", "ts": _ts(0), "counterparty": None}
    assert compute_fact("counterparty.is_new", bad_tr, history, state) is None

    # event.* lookup
    assert compute_fact("event.rail", tr, history, state) == "NPSB"
    assert compute_fact("event.memo", _transfer(memo=""), history, state) == ""
    assert compute_fact("event.memo", tr, history, state) is None


# ---------------------------------------------------------------------------
# Rule evaluator: operators, strict types, combinators, ordering, stop, facts
# ---------------------------------------------------------------------------

def test_rule_operators_and_strict_types() -> None:
    def eval_one(cond: dict, event: dict, state: dict | None = None) -> bool:
        ruleset = {
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-1",
                    "priority": 1,
                    "enabled": True,
                    "when": cond,
                    "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
                    "stop": False,
                }
            ],
        }
        decision, _, matched, _, _ = evaluate_ruleset(ruleset, event, [], state or {})
        return decision == "HOLD" and matched == ["R-1"]

    ev = _transfer(amount=500, memo="Café rent \u00e9", device_id=None)
    ev["flag"] = True
    ev["num_one"] = 1

    # eq / neq with strict types (bool != int)
    assert eval_one({"fact": "event.flag", "op": "eq", "value": True}, ev) is True
    assert eval_one({"fact": "event.flag", "op": "eq", "value": 1}, ev) is False
    assert eval_one({"fact": "event.flag", "op": "neq", "value": 1}, ev) is False  # wrong type -> false
    assert eval_one({"fact": "event.num_one", "op": "neq", "value": 2}, ev) is True
    assert eval_one({"fact": "event.memo", "op": "neq", "value": "x"}, _transfer()) is False  # missing -> false

    # gt / gte / lt / lte (booleans are not numbers)
    assert eval_one({"fact": "event.amount", "op": "gt", "value": 499}, ev) is True
    assert eval_one({"fact": "event.amount", "op": "gt", "value": 500}, ev) is False
    assert eval_one({"fact": "event.amount", "op": "gte", "value": 500}, ev) is True
    assert eval_one({"fact": "event.amount", "op": "lt", "value": 501}, ev) is True
    assert eval_one({"fact": "event.amount", "op": "lte", "value": 500}, ev) is True
    assert eval_one({"fact": "event.flag", "op": "gte", "value": 1}, ev) is False
    assert eval_one({"fact": "event.amount", "op": "gt", "value": "100"}, ev) is False

    # in / not_in (empty array, element of another type never equals, missing -> false)
    assert eval_one({"fact": "event.rail", "op": "in", "value": []}, ev) is False
    assert eval_one({"fact": "event.rail", "op": "not_in", "value": []}, ev) is True
    assert eval_one({"fact": "event.num_one", "op": "in", "value": [True, "1"]}, ev) is False
    assert eval_one({"fact": "event.num_one", "op": "not_in", "value": [True, "1"]}, ev) is True
    assert eval_one({"fact": "event.memo", "op": "not_in", "value": ["a"]}, _transfer()) is False  # missing -> false
    assert eval_one({"fact": "event.counterparty", "op": "not_in", "value": []}, ev) is False  # dict -> wrong type

    # contains_any: NFC + lowercase, substring, "" matches present string, empty array -> false
    assert eval_one({"fact": "event.memo", "op": "contains_any", "value": ["e\u0301", "xyz"]}, ev) is True
    assert eval_one({"fact": "event.memo", "op": "contains_any", "value": ["RENT"]}, ev) is True
    assert eval_one({"fact": "event.memo", "op": "contains_any", "value": [""]}, _transfer(memo="")) is True
    assert eval_one({"fact": "event.memo", "op": "contains_any", "value": []}, ev) is False
    assert eval_one({"fact": "event.amount", "op": "contains_any", "value": ["500"]}, ev) is False
    assert eval_one({"fact": "event.memo", "op": "contains_any", "value": [""]}, _transfer()) is False  # missing

    # is_missing + not
    assert eval_one({"fact": "event.device_id", "op": "is_missing"}, ev) is True
    assert eval_one({"fact": "event.memo", "op": "is_missing"}, _transfer(memo="")) is False
    assert eval_one({"not": {"fact": "event.memo", "op": "eq", "value": "x"}}, _transfer()) is True

    # Empty all -> True; empty any -> False
    assert eval_one({"all": []}, ev) is True
    assert eval_one({"any": []}, ev) is False


def test_ruleset_ordering_stop_severity_freeze_and_facts() -> None:
    ruleset = {
        "version": "v1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            # Disabled rule: must not run and must not appear in facts
            {
                "id": "R-DISABLED",
                "priority": 1,
                "enabled": False,
                "when": {"fact": "f.cashouts_10m", "op": "gte", "value": 0},
                "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": True},
                "stop": True,
            },
            # Same priority=10: "R-10-A" runs before "R-10-a" (ASCII/codepoint)
            {
                "id": "R-10-a",
                "priority": 10,
                "enabled": True,
                "when": {"fact": "account.balance", "op": "gte", "value": 100},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
                "stop": True,
            },
            {
                "id": "R-10-A",
                "priority": 10,
                "enabled": True,
                "when": {"fact": "event.amount", "op": "gte", "value": 100},
                "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": False,
            },
            # Runs after R-10-a stops -> must NOT match, but f.undefined_99m MUST appear in facts as None
            {
                "id": "R-20",
                "priority": 20,
                "enabled": True,
                "when": {"fact": "f.undefined_99m", "op": "gte", "value": 1},
                "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True},
                "stop": False,
            },
        ],
    }

    ev = _transfer(amount=500, ts=_ts(30, 0, hour=11))
    state = {"balances": {"A-1": 1000}}
    decision, reasons, matched, should_freeze, facts = evaluate_ruleset(ruleset, ev, [], state)

    assert decision == "DECLINE"
    assert matched == ["R-10-A", "R-10-a"]
    # Duplicate ACCOUNT_TAKEOVER deduplicated, order preserved
    assert reasons == ["ACCOUNT_TAKEOVER"]
    # R-10-A was HOLD with freeze=True, R-10-a was DECLINE with freeze=False -> should_freeze MUST be False
    assert should_freeze is False
    # facts includes union of enabled non-event.* facts, including post-stop R-20, excluding R-DISABLED & event.*
    assert facts == {
        "account.balance": 1000,
        "f.undefined_99m": None,
    }


def test_ruleset_default_fallback_and_night0_seq6_example() -> None:
    # Night 0 seq 6 P-03 worked example from docs/KEYWORDS.md section H
    p03_ruleset = {
        "version": "v1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-ATO-03",
                "priority": 10,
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
            {
                "id": "R-OBS",
                "priority": 20,
                "enabled": True,
                "when": {
                    "all": [
                        {"fact": "counterparty.is_new", "op": "eq", "value": True},
                        {"fact": "f.out_count_10m", "op": "gte", "value": 5},
                    ]
                },
                "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": True},
                "stop": False,
            },
        ],
    }

    history = [
        _login(1, ts=_ts(10, 0, hour=10), customer_id="C-1", success=False),
        _login(2, ts=_ts(12, 0, hour=10), customer_id="C-1", success=False),
        {"seq": 3, "type": "SIM_SWAP", "ts": _ts(15, 0, hour=10), "customer": {"id": "C-1"}},
    ]
    seq6 = _transfer(seq=6, ts=_ts(30, 0, hour=10), account_id="A-1", customer_id="C-1", first_seen=None)
    decision, reasons, matched, should_freeze, facts = evaluate_ruleset(
        p03_ruleset, seq6, history, {"balances": {"A-1": 65000}}
    )
    assert decision == "HOLD"
    assert reasons == ["ACCOUNT_TAKEOVER"]
    assert matched == ["R-ATO-03"]
    assert should_freeze is False
    assert facts == {
        "f.failed_logins_45m": 2,
        "f.mins_since_sim_swap": 15,
        "counterparty.is_new": True,
        "f.out_count_10m": 0,
    }

    # No rules match -> default decision & reason
    decision2, reasons2, matched2, freeze2, facts2 = evaluate_ruleset(
        p03_ruleset, seq6, [], {"balances": {"A-1": 65000}}
    )
    assert decision2 == "APPROVE"
    assert reasons2 == ["NONE"]
    assert matched2 == []
    assert freeze2 is False
    assert facts2["f.mins_since_sim_swap"] is None
