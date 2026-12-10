# KEYWORDS.md: digest of the Night Watch keyword table

Put this in `docs/`. Source of truth is Rule Language PDF section 2; if anything here looks wrong, check the PDF.

## A. How features are computed (Rule Language 1.6)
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
Night 0 seq 6 expected facts: f.mins_since_sim_swap 15, counterparty.is_new true, f.out_count_10m 0, f.failed_logins_45m 2 (decision HOLD by R-ATO-03, balance_after 65000).
