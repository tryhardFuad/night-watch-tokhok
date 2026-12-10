import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from typing import Awaitable, Callable

EventProcessor = Callable[["SessionState", dict], Awaitable[tuple[int, dict]]]


def compute_payload_hash(event: dict) -> str:
    """Hash event payload ignoring received_at for idempotency checks."""
    canonical = {k: v for k, v in event.items() if k != "received_at"}
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass
class PendingEntry:
    event: dict
    payload_hash: str
    future: asyncio.Future


@dataclass
class SessionState:
    session_id: str
    config: dict = field(default_factory=dict)
    balances: dict[str, int] = field(default_factory=dict)
    frozen_accounts: set[str] = field(default_factory=set)
    holds: dict[int, dict] = field(default_factory=dict)
    hour_hold_counts: dict[str, int] = field(default_factory=dict)
    confirmed_fraud_payees: set[str] = field(default_factory=set)
    history: list[dict] = field(default_factory=list)
    stored_responses: dict[int, tuple[int, dict, str]] = field(default_factory=dict)
    skipped_seqs: set[int] = field(default_factory=set)
    next_seq: int = 1
    pending: dict[int, PendingEntry] = field(default_factory=dict)
    live_ruleset: dict = field(default_factory=dict)
    gap_timer_task: asyncio.Task | None = None
    _drain_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def init_from_config(self, config: dict) -> None:
        self.config = config
        self.balances = {
            acc["account_id"]: acc["balance"] for acc in config.get("accounts", [])
        }


_sessions: dict[str, SessionState] = {}


def get_session(session_id: str) -> SessionState | None:
    return _sessions.get(session_id)


def get_or_create_session(session_id: str) -> SessionState:
    if session_id not in _sessions:
        _sessions[session_id] = SessionState(session_id=session_id)
    return _sessions[session_id]


def reset_sessions() -> None:
    """Clear all in-memory sessions and cancel active timers (for tests)."""
    for session in _sessions.values():
        if session.gap_timer_task and not session.gap_timer_task.done():
            session.gap_timer_task.cancel()
        for entry in session.pending.values():
            if not entry.future.done():
                entry.future.cancel()
    _sessions.clear()


def _cancel_gap_timer(session: SessionState) -> None:
    if session.gap_timer_task and not session.gap_timer_task.done():
        session.gap_timer_task.cancel()
    session.gap_timer_task = None


def _ensure_gap_timer(session: SessionState, processor: EventProcessor) -> None:
    if session.gap_timer_task and not session.gap_timer_task.done():
        return
    timeout_ms = session.config.get("gap_timeout_ms", 1500)
    session.gap_timer_task = asyncio.create_task(
        _gap_timeout_coro(session, timeout_ms / 1000.0, processor)
    )


async def _gap_timeout_coro(
    session: SessionState, delay_s: float, processor: EventProcessor
) -> None:
    try:
        await asyncio.sleep(delay_s)
    except asyncio.CancelledError:
        return

    async with session._drain_lock:
        session.gap_timer_task = None
        if session.pending and session.next_seq not in session.pending:
            lowest = min(session.pending.keys())
            for missing_seq in range(session.next_seq, lowest):
                session.skipped_seqs.add(missing_seq)
            session.next_seq = lowest
        await _drain_locked(session, processor)


async def _drain_locked(session: SessionState, processor: EventProcessor) -> None:
    while session.next_seq in session.pending:
        _cancel_gap_timer(session)
        seq = session.next_seq
        entry = session.pending[seq]
        try:
            status, body = await processor(session, entry.event)
        except Exception as exc:
            session.pending.pop(seq, None)
            session.next_seq += 1
            if not entry.future.done():
                entry.future.set_exception(exc)
            continue

        session.stored_responses[seq] = (status, body, entry.payload_hash)
        session.pending.pop(seq, None)
        session.next_seq += 1
        if not entry.future.done():
            entry.future.set_result((status, body))

    if session.pending:
        _ensure_gap_timer(session, processor)


async def submit_event(
    session: SessionState, event: dict, processor: EventProcessor
) -> tuple[int, dict]:
    """Handle idempotency, stale/mismatch errors, and sequential seq ordering."""
    seq = event["seq"]
    p_hash = compute_payload_hash(event)

    if seq in session.stored_responses:
        status, body, stored_hash = session.stored_responses[seq]
        if p_hash == stored_hash:
            return status, body
        return 409, {"error": "PAYLOAD_MISMATCH"}

    if seq in session.pending:
        entry = session.pending[seq]
        if p_hash == entry.payload_hash:
            return await entry.future
        return 409, {"error": "PAYLOAD_MISMATCH"}

    if seq in session.skipped_seqs or seq < session.next_seq:
        return 409, {"error": "STALE_SEQ"}

    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    session.pending[seq] = PendingEntry(event=event, payload_hash=p_hash, future=fut)

    async with session._drain_lock:
        await _drain_locked(session, processor)

    return await fut
