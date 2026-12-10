"""Night Watch English rule compiler. Python 3.11+, standard library only."""
from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import logging
import os
import re
import sys
import urllib.error
import urllib.request

LOG = logging.getLogger(__name__)
CACHE = {}
REASONS = {
    "account takeover": "ACCOUNT_TAKEOVER", "mule activity": "MULE_ACTIVITY",
    "social engineering scam": "SOCIAL_ENGINEERING_SCAM", "card testing": "CARD_TESTING",
    "dormant reactivation": "DORMANT_REACTIVATION", "no fraud reason": "NONE",
}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
OPS = {"eq", "neq", "lt", "lte", "gt", "gte", "in", "not_in", "contains_any", "is_missing"}


class TranslationError(ValueError):
    """The supplied wording could not be translated reliably."""


class CompiledRuleset(dict):
    """JSON shape stays version/default/rules. Handler can inspect failed_ids."""
    def __init__(self, payload):
        super().__init__(version=payload["version"], default=copy.deepcopy(payload["default"]), rules=[])
        self.failed_ids = []


def leaf(fact, op, value):
    return {"fact": fact, "op": op, "value": value}


# Hide quoted strings before recognizing syntax, and restore the exact value at a leaf.
def mask_text(text):
    values = []
    def capture(match):
        values.append(json.loads(match[0]))
        return f" §{len(values) - 1}§ "
    masked = re.sub(r'"(?:[^"\\]|\\.)*"', capture, text)
    return " ".join(masked.lower().replace("’", "'").split()), values


def scalar(token, values):
    token = token.strip().removeprefix("the string ").removeprefix("the number ").strip()
    quoted = re.fullmatch(r"§(\d+)§", token)
    if quoted:
        return values[int(quoted[1])]
    if re.fullmatch(r"-?\d+|true|false|null", token):
        return json.loads(token)
    raise TranslationError("Unrecognized literal")


COMPARISONS = {
    "at least": "gte", "or more": "gte", "or less": "lte", "no more than": "lte",
    "at most": "lte", "more than": "gt", "less than": "lt",
    "is not equal to": "neq", "is something other than": "neq",
    "is equal to": "eq", "equals": "eq", "is": "eq",
}
FIELDS = {
    "amount": "event.amount", "payment amount": "event.amount", "memo": "event.memo",
    "risk score": "undefined.risk_score", "account balance": "account.balance", "available balance": "account.balance",
    "merchant country": "event.merchant.country", "merchant category": "event.merchant.category",
    "rail": "event.rail", "customer segment": "event.customer.segment",
    "hour": "txn.hour", "payee is new": "counterparty.is_new",
}
COMPARISON_PATTERN = "|".join(map(re.escape, sorted(COMPARISONS, key=len, reverse=True)))
TOKEN = r"(?:the (?:string|number) )?(?:§\d+§|-?\d+|true|false|null)"


# Natural-language names for historical measurements. Each window maps explicitly:
# several contest spellings are irregular, and unlisted windows must stay missing.
MEASUREMENTS = [
    ("number of bill payments from the same account", {20: "bills_20m"}),
    ("number of card payments with the same card", {5: "card_cnt_5m", 10: "card_count_10m", 15: "card_txn_15m", 30: "card_30m"}),
    ("number of cash-outs by the same customer", {60: "cash_count_60m"}),
    ("number of cash-outs from the same account", {10: "cashouts_10m"}),
    ("number of transfers or cash-outs of at least 10000 taka on the same device", {60: "dev_big_60m"}),
    ("number of failed logins on the same device", {30: "dev_fail_30m"}),
    ("number of failed logins by the same customer", {n: ("failed_25m" if n == 25 else f"failed_logins_{n}m") for n in (20,25,30,45,60)}),
    ("number of outgoing payments from the same account", {**{n: f"out_count_{n}m" for n in (10,15,20,25,30)}, 60: "out_cnt_60m"}),
    ("number of card payments of at most 100 taka with the same card", {10: "small_card_10m"}),
    ("number of different cash-out agents for the same account including this event", {90: "agents_90m"}),
    ("number of different sending accounts for the same payee including this event", {15: "senders_15m", 30: "cp_senders_30m", 60: "senders_to_cp_60m"}),
    ("number of different customers on the same device across logins and transfers", {60: "dev_people_60m"}),
    ("number of different login devices for the same customer", {60: "devices_60m"}),
    ("number of different sending accounts for the same payee", {60: "payers_60m"}),
    ("largest card payment with the same card including this event", {120: "card_max_120m"}),
    ("largest earlier card payment with the same card", {30: "card_max_30m"}),
    ("largest cash-out from the same account", {45: "cash_max_45m"}),
    ("largest transfer from the same account", {60: "tr_max_60m"}),
    ("sum of amounts on transfers and logins by the same customer", {60: "cust_amt_60m"}),
    ("sum of transfers to new payees from the same account", {90: "out_new_sum_90m"}),
    ("sum of outgoing payments from the same account including this event", {30: "out_sum_30m_inc"}),
    ("sum of outgoing payments from the same account", {n: f"out_sum_{n}m" for n in (15,30,60,90)}),
]

FIELDS.update({
    "minutes since the latest sim swap": "f.mins_since_sim_swap",
    "minutes since the latest password reset": "f.mins_since_reset",
    "minutes since the latest device change": "f.mins_since_device_change",
    "minutes since the latest failed login": "f.mins_since_fail",
    "minutes since the latest successful login": "f.mins_since_login",
    "minutes since the latest outgoing payment": "f.mins_since_out",
    "last transfer memo": "f.last_memo", "last transfer or cash-out memo": "f.last_out_memo",
    "last password reset method": "f.last_reset_method", "latest new device id": "f.new_device",
    "payee is confirmed fraudulent": "counterparty.confirmed_fraud",
    "days since the customer first paid this payee": "counterparty.first_seen_days",
    "minutes since the customer last added this payee": "counterparty.mins_since_beneficiary_add",
    "amount as a percentage of average monthly outgoing payments": "txn.amount_pct_of_monthly_avg",
    "location matches the customer's home": "txn.geo_is_home",
    "customer age band": "event.customer.age_band", "account age in days": "event.customer.account_age_days",
    "days since the customer was last active": "event.customer.last_active_days",
    "customer id": "event.customer.id", "average monthly outgoing amount": "event.customer.avg_monthly_out",
    "customer home location": "event.customer.home_geo", "event type": "event.type",
    "account id": "event.account_id", "device id": "event.device_id", "location": "event.geo",
    "payee account id": "event.counterparty.account_id", "payee bank": "event.counterparty.bank",
    "payee name": "event.counterparty.name", "payee first seen date": "event.counterparty.first_seen",
    "agent id": "event.agent_id", "card id": "event.card_id", "merchant id": "event.merchant.id",
    "entry mode": "event.entry_mode", "biller category": "event.biller_category", "salary source": "event.source",
    "source country": "event.source_country", "login success": "event.success", "old device id": "event.old_device_id",
    "new device id": "event.new_device_id", "reset method": "event.method",
    "beneficiary account id": "event.beneficiary.account_id", "beneficiary bank": "event.beneficiary.bank",
    "beneficiary name": "event.beneficiary.name", "referenced sequence number": "event.ref_seq",
    "verdict": "event.verdict",
})


def named_facts(s):
    for name, windows in MEASUREMENTS:
        match = re.match(r"(?:the )?" + re.escape(name) + r" in the (?:last |previous )?(\d+) minutes(?: before (?:this event|this one))? ", s)
        if match:
            window = int(match[1])
            fact = ("f." + windows[window] if window in windows else
                    "undefined." + name.replace(" ", "_") + f"_{window}m")
            yield fact, s[match.end():]
    for name, fact in FIELDS.items():
        match = re.match(r"(?:the )?" + re.escape(name) + " ", s)
        if match:
            yield fact, s[match.end():]


def parse_leaf(s, values):
    # Feature phrases with an embedded window and a separate comparison threshold.
    patterns = [
        (r"(?:the |this )?customer (?:has )?failed to log in (\d+) (or more|or less) times in the (\d+) minutes before this (?:event|one)",
         "login"),
        (r"(?:the |this )?account (?:has already sent|already made) (at least )?(\d+)( or more)? outgoing payments? in the (\d+) minutes before this (?:event|one)",
         "out"),
    ]
    for pattern, kind in patterns:
        m = re.fullmatch(pattern, s)
        if m and kind == "login":
            window = int(m[3])
            fact = "f.failed_25m" if window == 25 else f"f.failed_logins_{window}m"
            return leaf(fact, COMPARISONS[m[2]], int(m[1]))
        if m and kind == "out" and (m[1] or m[3]):
            window = int(m[4])
            fact = "f.out_cnt_60m" if window == 60 else f"f.out_count_{window}m"
            return leaf(fact, "gte", int(m[2]))
    m = re.fullmatch(r"(?:their sim was swapped|the customer's (?:latest sim swap was|sim was swapped)) (\d+) minutes ago (or less|or more)", s)
    if m:
        return leaf("f.mins_since_sim_swap", COMPARISONS[m[2]], int(m[1]))
    if re.fullmatch(r"(?:it's a )?transfer to a payee (?:they have|this customer has) never paid before", s):
        return leaf("counterparty.is_new", "eq", True)

    shorthand = {
        "the customer is elderly": ("event.customer.segment", "ELDERLY"),
        "the customer is aged 60 or more": ("event.customer.age_band", "60+"),
        "the payee is new": ("counterparty.is_new", True),
        "the payee is confirmed fraudulent": ("counterparty.confirmed_fraud", True),
    }
    if s in shorthand:
        fact, value = shorthand[s]
        return leaf(fact, "eq", value)
    rail = re.fullmatch(r"(?:it is |it's |the transfer is )?sent by (rtgs|internal|npsb|beftn)", s)
    if rail:
        return leaf("event.rail", "eq", rail[1].upper())
    for fact, tail in named_facts(s):
        if tail == "is missing or null":
            return leaf(fact, "is_missing", None)
        m = re.fullmatch(r"(?:is )?(" + COMPARISON_PATTERN + r") (" + TOKEN + r")(?: taka)?", tail)
        if m:
            return leaf(fact, COMPARISONS[m[1]], scalar(m[2], values))
        m = re.fullmatch(r"(?:is )?(" + TOKEN + r")(?: taka)? (or more|or less)", tail)
        if m:
            return leaf(fact, COMPARISONS[m[2]], scalar(m[1], values))
        m = re.fullmatch(r"(contains any of these, ignoring case|is one of|is none of)(?: these)?\s*:?\s*(.+)", tail)
        if m:
            op = {"is one of": "in", "is none of": "not_in",
                  "contains any of these, ignoring case": "contains_any"}[m[1]]
            if m[2] == "an empty list of values, which is never true" and op == "in":
                return leaf(fact, op, [])
            tokens = re.split(r"\s*,\s*(?:(?:and|or) )?| (?:and|or) ", m[2])
            return leaf(fact, op, [scalar(t, values) for t in tokens])
    raise TranslationError("Unrecognized condition wording")


def condition(s, values, depth=0):
    if depth > 5:
        raise TranslationError("Condition exceeds supported nesting")
    s = s.strip(" .,")
    if s == "all of an empty list of conditions are met, which is always true":
        return {"all": []}
    if s.startswith("it is not the case that "):
        return {"not": condition(s.removeprefix("it is not the case that "), values, depth + 1)}
    try:
        return parse_leaf(s, values)
    except TranslationError:
        pass
    # Explicit child groups protect their own connectors, e.g. A and either B or C.
    for prefix, op, delimiter in [
        ("both ", "all", "and"), ("all of these: ", "all", "and"),
        ("either ", "any", "or"), ("any one of these: ", "any", "or"),
        ("", "all", "and"),
    ]:
        if not s.startswith(prefix):
            continue
        body = s[len(prefix):]
        # First try binary splits. Accept only if both halves parse completely.
        for split in re.finditer(r",?\s+" + delimiter + r"\s+", body):
            try:
                left = condition(body[:split.start()], values, depth + 1)
                right = condition(body[split.end():], values, depth + 1)
                return {op: [left, right]}
            except TranslationError:
                continue
        if prefix:
            break
    raise TranslationError("Condition needs the free-wording translator")


def local_translation(text):
    s, values = mask_text(text)
    if len(re.findall(r"\b(?:and|or)\b", s)) > 12:
        raise TranslationError("Use the free-wording translator for longer rules")
    s = re.sub(r"\s*\((?:a transfer, mfs cash-out, card payment or bill payment|transfers, mfs cash-outs, card payments or bill payments)\)", "", s)
    stop = re.search(r"(?:,? and |\. once that matches, )(don't check any further rules|keep checking the rest)\.?$", s)
    if not stop:
        raise TranslationError("Expected a stop or continue instruction")
    s = s[:stop.start()].strip(" .,")
    outcome = (r"(approve|decline|hold) it(?: for the analysts)? "
               r"(?:as (?:an? )?|with )(account takeover|mule activity|social engineering scam|card testing|dormant reactivation|no fraud reason)"
               r"((?:,? (?:and )?freeze the account)?)")
    last = re.fullmatch(r"if (.+?), (?:then )?" + outcome, s)
    first = re.fullmatch(outcome + r" (?:when|if) (.+)", s)
    if last:
        expr, decision, reason, freeze = last.groups()
    elif first:
        decision, reason, freeze, expr = first.groups()
    else:
        raise TranslationError("Unrecognized rule structure")
    # A spoken list of three conditions, including an explicitly grouped final item.
    expr = expr.removeprefix("three things come together: ")
    triple = re.fullmatch(r"(.+?), (?:and )?(.+?), and (?:on top of both of those )?((?:either|both) .+)", expr)
    when = ({"all": [condition(part, values) for part in triple.groups()]}
            if triple else condition(expr, values))
    return {"when": when, "then": {"decision": decision.upper(), "reason": REASONS[reason],
                                   "freeze": bool(freeze)}, "stop": stop[1].startswith("don't")}


DESK_REFERENCE = """ How features are computed (Rule Language 1.6)
- History = every valid, non-duplicate event already processed in this night, in seq order, whatever decision it got. Lost, invalid and duplicate events are not in it.
- A feature sees the whole night so far, including events from before the RULES_UPDATE whose rule first reads it.
- A past event counts only if its value at the feature's KEY equals the current event's value at that key. If the current event has no value at the key, the feature is missing (null). A past event with no value there never counts. (Example: MFS_CASHOUT has no `device_id`, so it never counts for device features.)
- Window W: past `ts` in `[t-W, t]`, both ends included, `t` = current event's `ts`. "Minutes since" = whole minutes, rounded down.
- "Current counts" = the current event is also included if it qualifies (right type, has the key and the aggregated field).
- Empty result: counts and sums give 0; max, last-value and minutes-since give missing.
- Undefined things (a window or feature not listed below) read as missing. Never compute them yourself.
- OUT types = TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY.

## B. Features (key = what must match the current event)

### Counts (past events only, current does not count, empty = 0)
| Keyword | Counts events of | Filter | Key | Window (min) |
|---|---|---|---|---|
| f.bills_20m | BILL_PAY | | account_id | 20 |
| f.card_30m | CARD_TXN | | card_id | 30 |
| f.card_cnt_5m | CARD_TXN | | card_id | 5 |
| f.card_count_10m | CARD_TXN | | card_id | 10 |
| f.card_txn_15m | CARD_TXN | | card_id | 15 |
| f.cash_count_60m | MFS_CASHOUT | | customer.id | 60 |
| f.cashouts_10m | MFS_CASHOUT | | account_id | 10 |
| f.dev_big_60m | TRANSFER, MFS_CASHOUT | amount >= 10000 | device_id | 60 |
| f.dev_fail_30m | LOGIN | success == false | device_id | 30 |
| f.failed_25m | LOGIN | success == false | customer.id | 25 |
| f.failed_logins_{N}m, N in 20,30,45,60 | LOGIN | success == false | customer.id | N |
| f.out_cnt_60m | OUT types | | account_id | 60 |
| f.out_count_{N}m, N in 10,15,20,25,30 | OUT types | | account_id | N |
| f.small_card_10m | CARD_TXN | amount <= 100 | card_id | 10 |

### Distinct counts
| Keyword | Distinct values of | Among | Key | Window | Current counts? |
|---|---|---|---|---|---|
| f.agents_90m | event.agent_id | MFS_CASHOUT | account_id | 90 | yes |
| f.cp_senders_30m | event.account_id | TRANSFER | counterparty.account_id | 30 | yes |
| f.dev_people_60m | event.customer.id | LOGIN, TRANSFER | device_id | 60 | no |
| f.devices_60m | event.device_id | LOGIN | customer.id | 60 | no |
| f.payers_60m | event.account_id | TRANSFER | counterparty.account_id | 60 | no |
| f.senders_15m | event.account_id | TRANSFER | counterparty.account_id | 15 | yes |
| f.senders_to_cp_60m | event.account_id | TRANSFER | counterparty.account_id | 60 | yes |
Values of different types differ. Empty = 0.

### Max (empty = missing)
| Keyword | Max of amount over | Key | Window | Current counts? |
|---|---|---|---|---|
| f.card_max_120m | CARD_TXN | card_id | 120 | yes |
| f.card_max_30m | CARD_TXN | card_id | 30 | no |
| f.cash_max_45m | MFS_CASHOUT | account_id | 45 | no |
| f.tr_max_60m | TRANSFER | account_id | 60 | no |

### Sums (events without amount are skipped; empty = 0)
| Keyword | Sum of amount over | Filter | Key | Window | Current counts? |
|---|---|---|---|---|---|
| f.cust_amt_60m | TRANSFER, LOGIN | | customer.id | 60 | no |
| f.out_new_sum_90m | TRANSFER | counterparty.first_seen missing or null | account_id | 90 | no |
| f.out_sum_30m_inc | OUT types | | account_id | 30 | yes |
| f.out_sum_{N}m, N in 15,30,60,90 | OUT types | | account_id | N | no |

### Latest value (latest earlier event; missing if none or the field is absent)
| Keyword | Value | From | Key |
|---|---|---|---|
| f.last_memo | event.memo | TRANSFER | account_id |
| f.last_out_memo | event.memo | TRANSFER, MFS_CASHOUT | account_id |
| f.last_reset_method | event.method | PASSWORD_RESET | customer.id |
| f.new_device | event.new_device_id | DEVICE_CHANGE | customer.id |

### Minutes since (whole minutes, rounded down; no window; missing if none)
| Keyword | Latest earlier event | Key |
|---|---|---|
| f.mins_since_device_change | DEVICE_CHANGE | customer.id |
| f.mins_since_fail | LOGIN with success == false | customer.id |
| f.mins_since_login | LOGIN with success == true | customer.id |
| f.mins_since_out | OUT types | account_id |
| f.mins_since_reset | PASSWORD_RESET | customer.id |
| f.mins_since_sim_swap | SIM_SWAP | customer.id |

Decoys to watch: `f.out_cnt_60m` (count, 60 min) vs `f.out_count_{N}m` (no 60); `f.failed_25m` vs `f.failed_logins_{N}m` (no 25); `f.card_30m` (count) vs `f.card_max_30m` (max); `f.out_sum_30m_inc` (current counts) vs `f.out_sum_30m`; `f.cash_count_60m` (customer key) vs `f.cashouts_10m` (account key). A window not listed (for example outgoing payments in 45 minutes) is undefined: read as missing.

## C. Built-in facts (money-out events only unless stated)
| Keyword | Value |
|---|---|
| account.balance | available balance of account_id just before this event |
| txn.hour | hour 0-23 on the Dhaka clock at `ts` (ts is already +06:00) |
| txn.geo_is_home | `geo == customer.home_geo`; missing if the event has no `geo` (CARD_TXN, BILL_PAY) |
| txn.amount_pct_of_monthly_avg | floor(amount * 100 / max(1, avg_monthly_out)) |
| counterparty.is_new | `first_seen` is null (TRANSFER only) |
| counterparty.first_seen_days | days between the `first_seen` date and the event's Dhaka date; missing if first_seen null (TRANSFER only) |
| counterparty.confirmed_fraud | a FRAUD verdict on an earlier transfer to this payee (TRANSFER only) |
| counterparty.mins_since_beneficiary_add | whole minutes since this customer's latest BENEFICIARY_ADD with `beneficiary.account_id == counterparty.account_id`; missing if never (TRANSFER only) |

## D. Event fields (`event.<dotted path>`, from the current event; absent or null = missing; "" is present)
type, amount, account_id, customer.{id, segment, age_band, account_age_days, last_active_days, avg_monthly_out, home_geo}, geo, device_id, rail, memo,
counterparty.{account_id, bank, name, first_seen}, agent_id, card_id, merchant.{id, category, country}, entry_mode, biller_category, source, source_country,
success, old_device_id, new_device_id, method, beneficiary.{account_id, bank, name}, ref_seq, verdict.
Enums: segment STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL; age_band 18-25, 26-35, 36-45, 46-59, 60+; rail NPSB, BEFTN, RTGS, INTERNAL; entry_mode ONLINE, POS; verdict FRAUD, LEGIT.
`facts` never echoes `event.*`.

## E. Operators
eq, neq (same JSON type); gt, gte, lt, lte (integers; fact must be a number; booleans are not numbers); in, not_in (array; empty: in false, not_in true; element of another type never equals);
contains_any (array of strings; NFC + lowercase both sides; substring; empty array false; fact must be a string; "" element matches any present string); is_missing.
Every operator except is_missing gives false when the fact is missing, null or the wrong type. This includes neq and not_in.

## F. Compiled rule shape (target of the compiler)
```
{ "id": str, "when": cond, "then": {"decision": APPROVE|HOLD|DECLINE, "reason": FRAUD_FAMILY|NONE, "freeze": bool}, "stop": bool }
cond = {"fact": keyword, "op": operator, "value": v} | {"all": [cond...]} | {"any": [cond...]} | {"not": cond}
```
Rules arrive as `{id, priority, enabled, text}`; ruleset has `version`, `default {decision, reason}`, `rules`. Reasons: ACCOUNT_TAKEOVER, MULE_ACTIVITY, SOCIAL_ENGINEERING_SCAM, CARD_TESTING, DORMANT_REACTIVATION, NONE.

## G. How the desk speaks (what each phrase compiles to)
| Said | Meaning |
|---|---|
| "X or more", "at least X" | gte |
| "X or less", "no more than X" | lte |
| "more than X" / "less than X" | gt / lt |
| "is not equal to", "is something other than" | neq |
| "it is not the case that ..." (once over a whole group) | not |
| "is missing or null" | is_missing |
| "is one of" / "is none of" (also for one element) | in / not_in |
| "contains any of these, ignoring case: ..." | contains_any |
| "both ... and ...", "all of these: ...", "three things: ..." | all |
| "either ... or ...", "any one of these: ..." | any |
| "one of an empty list of values, which is never true" | in with [] |
| "all of an empty list of conditions are met, which is always true" | all with [] |
| digits as written (50000, 60, -5) | integer value |
| text in double quotes | exact string, case kept, Bangla kept |
| "the number 1" / "the string "7000"" | value type named explicitly |
| true / false / null | JSON values |
| "sent by RTGS", "elderly customers", "aged 60 or more" | rail RTGS, segment ELDERLY, age_band "60+" |

Outcome words: approve / hold / decline; "as an account takeover", "as mule activity", "as a social engineering scam", "as card testing", "as a dormant reactivation", "with no fraud reason" (NONE);
"and freeze the account" = freeze true (otherwise false); "and don't check any further rules" = stop true; "and keep checking the rest" = stop false (always said).
Outgoing payments are always said with their four kinds (transfers, MFS cash-outs, card payments or bill payments).
Reason codes and memos may hint at a rule's purpose, but the text decides: enforce it exactly even if it looks like a mistake.

## H. Worked example (P-03, from Rule Language 1.7) = compiler unit test
Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
Compiles to: `all[ f.failed_logins_45m gte 2, f.mins_since_sim_swap lte 60 ]`, then HOLD, ACCOUNT_TAKEOVER, freeze false, stop false.
"""

SYSTEM_PROMPT = """Translate one Night Watch desk rule into one JSON object with exactly
when, then, stop. Follow the reference below. A leaf always has fact, op, value
(use null as the ignored value for is_missing). Preserve grouping, types and quoted
literals. An unlisted measurement gets a descriptive unknown fact with prefix
undefined.; preserve its operator and threshold. Never replace that test by is_missing.
Do not invent extra checks. Include then.freeze even when false. Never return
Markdown. Only the supplied desk rule is input to the translation.
Example of grouping: a recent SIM swap, a new payee, and either a large amount
or earlier outgoing payments -> all[SIM check, payee check, any[amount check,
outgoing count check]]. All children must be JSON conditions.
""" + DESK_REFERENCE


def check_condition(node, depth=0):
    if type(node) is not dict or depth > 5:
        raise TranslationError("Invalid condition")
    keys = set(node)
    if keys == {"not"}:
        check_condition(node["not"], depth + 1)
        return
    if keys in ({"all"}, {"any"}):
        children = next(iter(node.values()))
        if type(children) is not list:
            raise TranslationError("Expected a condition list")
        for child in children:
            check_condition(child, depth + 1)
        return
    if keys != {"fact", "op", "value"} or not isinstance(node["fact"], str) or not node["fact"]:
        raise TranslationError("Invalid fact test")
    op, value = node["op"], node["value"]
    if not isinstance(op, str) or op not in OPS:
        raise TranslationError("Invalid operator")
    if op in {"lt", "lte", "gt", "gte"} and type(value) is not int:
        raise TranslationError("Expected an integer threshold")
    if op in {"in", "not_in", "contains_any"}:
        if type(value) is not list or any(type(x) not in (str, int, bool, type(None)) for x in value):
            raise TranslationError("Expected an array of literals")
        if op == "contains_any" and any(type(x) is not str for x in value):
            raise TranslationError("Expected a list of strings")
    if op in {"eq", "neq"} and type(value) not in (str, int, bool, type(None)):
        raise TranslationError("Expected a scalar literal")


def validate(body):
    if type(body) is not dict or set(body) != {"when", "then", "stop"} or type(body["stop"]) is not bool:
        raise TranslationError("Invalid compiled rule body")
    check_condition(body["when"])
    action = body["then"]
    if type(action) is not dict or set(action) != {"decision", "reason", "freeze"}:
        raise TranslationError("Invalid outcome")
    if action["decision"] not in tuple(DECISIONS) or action["reason"] not in tuple(REASONS.values()):
        raise TranslationError("Unknown outcome")
    if type(action["freeze"]) is not bool or (action["freeze"] and action["decision"] != "DECLINE"):
        raise TranslationError("Invalid freeze flag")
    return body


def remote_translation(texts, url, model):
    # Batch the misses so a ruleset has one network round trip. Indices keep
    # successful translations associated with the correct original text.
    payload = {"model": model, "temperature": 0, "messages": [
        {"role": "system", "content": SYSTEM_PROMPT + "\nBatch mode: input is an array of desk rules. Return a JSON object keyed by input index as a string, starting at 0. Each value is a compiled body. Use null for an untranslatable item."},
        {"role": "user", "content": json.dumps(texts, ensure_ascii=False)},
    ]}
    headers = {"Content-Type": "application/json"}
    if token := os.getenv("NIGHT_WATCH_API_KEY"):
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
    with urllib.request.urlopen(request, timeout=4.5) as response:
        envelope = json.load(response)
    body = json.loads(envelope["choices"][0]["message"]["content"])
    if not isinstance(body, dict):
        raise TranslationError("Expected a batch response object")
    return body


async def compile_ruleset(rules_payload: dict) -> dict:
    """Compile a well-formed contest ruleset. Individual failures go to failed_ids."""
    result = CompiledRuleset(rules_payload)
    entries = []
    missing = {}
    for rule in rules_payload["rules"]:
        text = rule["text"]
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        entries.append((rule, digest))
        if digest in CACHE or digest in missing:
            continue
        try:
            CACHE[digest] = validate(local_translation(text))
        except (ValueError, IndexError, RecursionError):
            missing[digest] = text

    url, model = os.getenv("NIGHT_WATCH_CHAT_URL"), os.getenv("NIGHT_WATCH_MODEL")
    if missing and url and model:
        try:
            batch = await asyncio.wait_for(
                asyncio.to_thread(remote_translation, list(missing.values()), url, model), 5.0)
        except (OSError, ValueError, IndexError, KeyError, TypeError, TimeoutError) as exc:
            LOG.warning("Translation service failed (%s)", type(exc).__name__)
            batch = {}
        for index, digest in enumerate(missing):
            try:
                CACHE[digest] = validate(batch.get(str(index)))
            except TranslationError:
                continue

    for rule, digest in entries:
        if digest not in CACHE:
            result.failed_ids.append(rule["id"])
            continue
        metadata = {key: rule[key] for key in ("id", "priority", "enabled")}
        result["rules"].append({**metadata, **copy.deepcopy(CACHE[digest])})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("text", nargs="?", help="one English rule (default: read standard input)")
    parser.add_argument("--ruleset", action="store_true", help="read a complete ruleset JSON instead")
    args = parser.parse_args()
    if args.text is not None:
        source = args.text
    elif sys.stdin.isatty() and not args.ruleset:
        print("Enter one bank rule, then press Enter.", file=sys.stderr)
        source = input()
    else:
        source = sys.stdin.read()
    try:
        payload = json.loads(source) if args.ruleset else {
            "version": "manual", "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "manual-1", "priority": 1, "enabled": True, "text": source.strip()}],
        }
        result = asyncio.run(compile_ruleset(payload))
    except (ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"Invalid input: {exc}\n")
    if result.failed_ids:
        print("Could not translate: " + ", ".join(result.failed_ids)
              + ". Check the wording or configure NIGHT_WATCH_CHAT_URL and NIGHT_WATCH_MODEL.",
              file=sys.stderr)
    if args.ruleset or result["rules"]:
        print(json.dumps(result if args.ruleset else result["rules"][0], ensure_ascii=False, indent=2))
    return 1 if result.failed_ids else 0


if __name__ == "__main__":
    raise SystemExit(main())
