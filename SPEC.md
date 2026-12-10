# NIGHT WATCH: condensed spec (source of truth for the coding model)

Build ONE HTTP service: `GET /health` -> 200 `{"status":"ok"}`, `POST /decide` -> one JSON response per event.
Per `session_id` keep in-memory state (one session = one night, fully isolated). Any language. Single process (no multi-worker; state is in memory).
Timeouts: 8 s per /decide (incl. events held back and rule compilation). Grader runs several nights at once, bursts of ~30 requests.

## 1. Event types
Envelope on every event: `session_id, seq(int), type, ts, received_at`. ts format exactly `YYYY-MM-DDTHH:MM:SS+06:00`. ts strictly increases with seq. `received_at` is NEVER used. Unlisted extra fields: ignore.
seq=1 is SESSION_START (sent alone, grader waits for ACK). Last seq is SESSION_END.

| type | extra required fields |
|---|---|
| SESSION_START | config{night_start,night_end,hold_capacity_per_hour,gap_timeout_ms,accounts[{account_id,customer_id,balance}],rules} |
| RULES_UPDATE | rules (complete replacement ruleset) |
| SESSION_END | - |
| LOGIN | customer, device_id, geo, success(bool) |
| DEVICE_CHANGE | customer, old_device_id, new_device_id |
| SIM_SWAP | customer |
| PASSWORD_RESET | customer, device_id, method |
| BENEFICIARY_ADD | customer, beneficiary{account_id,bank,name} |
| ANALYST_VERDICT | ref_seq(int), verdict(FRAUD|LEGIT) |
| TRANSFER (money-out) | customer, account_id, amount, rail(NPSB|BEFTN|RTGS|INTERNAL), device_id, geo, counterparty{account_id,bank,name,first_seen(date|null, KEY REQUIRED)}, memo(optional/null) |
| MFS_CASHOUT (money-out) | customer, account_id, amount, agent_id, geo, memo(optional) |
| CARD_TXN (money-out) | customer, account_id, amount, card_id, merchant{id,category,country}, entry_mode(ONLINE|POS) |
| BILL_PAY (money-out) | customer, account_id, amount, biller_category |
| SALARY_CREDIT (money-in) | customer, account_id, amount, source |
| REMITTANCE_IN (money-in) | customer, account_id, amount, source_country |

customer block (all required): `id, segment(STUDENT|SALARIED|BUSINESS|ELDERLY|EXPAT_FAMILY|GENERAL), age_band(18-25|26-35|36-45|46-59|60+), account_age_days, last_active_days, avg_monthly_out, home_geo`.
`amount` = positive integer (bool and float are INVALID). Each customer owns exactly one account.

## 2. Validation (HTTP 400 `{"error":CODE}` unless noted). Each bad event has exactly ONE problem. An invalid event changes NO state, is NOT stored, does NOT take its seq's turn (the slot stays open: a valid event with that seq may come later), and must NOT enter the ordering buffer (validate on arrival, before buffering).
- MALFORMED_JSON: body not valid JSON or not an object
- MISSING_FIELD: required field absent OR null (exceptions: memo may be absent/null; counterparty.first_seen may be null but the key must exist)
- INVALID_FIELD: wrong type / impossible value (amount not int or <=0, bool-as-int, unknown rail/segment/age_band/verdict/entry_mode, malformed ts, success not bool, seq not positive int ...)
- UNKNOWN_TYPE: type not in table
- UNKNOWN_SESSION: no SESSION_START seen for session_id
- UNKNOWN_ACCOUNT: money event account_id not in config.accounts, or INTERNAL transfer counterparty.account_id not in config.accounts
- 409 PAYLOAD_MISMATCH: seq already stored but payload differs (compare payload ignoring received_at)
- 409 STALE_SEQ: event arrives after the night already moved past its seq without it (slot was given up)
- 422 COMPILATION_FAILED: only on SESSION_START / RULES_UPDATE when rules cannot be compiled. It DOES take the seq's turn. Duplicate of it gets the same 422. After failed SESSION_START: night exists, no rules, every engine-reaching event gets the ruleset default. After failed RULES_UPDATE: previous ruleset stays.

## 3. Ordering, duplicates, gaps
- Process events strictly in seq order per session. If seq k arrives while k-1 not processed: HOLD the HTTP request (await) until the gap closes, then process in order and answer.
- Gap timeout = config.gap_timeout_ms (1500). If the missing seq has not arrived by then, GIVE UP the slot (never processed, not in history, no money effect) and continue. A late copy (>=4 s later) -> 409 STALE_SEQ.
- Waves: out-of-order events are staggered <=100 ms. Everything must still answer < 8 s.
- Duplicate (same seq, same payload): return EXACTLY the stored first response (status + body), even if rules changed since. Same for a stored 422.
- Verdict whose ref_seq was never processed / given up / in future / not money / not HOLD / already resolved: plain ACK, no money effect.

## 4. Responses
Non-money event (and SESSION_START/RULES_UPDATE success, SESSION_END, ANALYST_VERDICT): 
`{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`

Money event:
```
{"decision":"APPROVE|HOLD|DECLINE","reason_codes":[...],"matched_rules":[...],"actions":[] or [{"type":"FREEZE","account_id":"A-.."}],
 "balance_after":int,"facts":{...},"explanation":"string (not scored)"}
```
facts: only for events that reached the rule engine (else {} or omit). Contains EVERY built-in fact and f.* feature read by ANY ENABLED rule of the live ruleset (even if that rule was skipped by an earlier stop), value or null if missing. Never echo event.* fields, disabled rules' facts, or features no rule reads. Names not in the keyword table: null or omit.
System reason codes: ACCOUNT_FROZEN, INSUFFICIENT_FUNDS, HOLD_CAPACITY_EXCEEDED. Fraud reasons: ACCOUNT_TAKEOVER, MULE_ACTIVITY, SOCIAL_ENGINEERING_SCAM, CARD_TESTING, DORMANT_REACTIVATION, NONE.

## 5. Pipeline for a valid new money event (money-out = TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY; money-in = SALARY_CREDIT, REMITTANCE_IN)
1. Money-in: credit amount (even if frozen); APPROVE, reasons ["NONE"], matched [], actions [], balance_after. No rules.
2. Account frozen -> DECLINE ["ACCOUNT_FROZEN"], matched [], actions [].
3. available balance < amount -> DECLINE ["INSUFFICIENT_FUNDS"], matched [], actions [].
4. Evaluate live rules (section 6).
5. Decision HOLD but this Dhaka-hour's capacity used up -> decision APPROVE, reason_codes ["HOLD_CAPACITY_EXCEEDED"], matched_rules unchanged.
6. Final DECLINE and any matched DECLINE rule has freeze=true -> actions [FREEZE], account frozen forever. Else [].
7. Apply money, set balance_after, STORE response under seq.
Steps 2,3 responses are stored and also enter history. DECLINE changes no money. APPROVE debits. HOLD reserves (lowers available balance). Approved INTERNAL transfer credits receiver A- account immediately. Held INTERNAL credits receiver only on later LEGIT.
Hold capacity: max `hold_capacity_per_hour` FINAL holds per Dhaka clock hour of the held event's ts. Only final HOLDs count. Never refunded in that hour, even when resolved.
ANALYST_VERDICT on an open HOLD: FRAUD -> release reservation back to sender; LEGIT -> capture (final debit) + credit receiver if INTERNAL. FRAUD on ANY processed TRANSFER, whatever was decided about it (approved, declined, held, already resolved), marks counterparty.account_id as confirmed fraud forever (counterparty.confirmed_fraud=true for later transfers to that payee). Repeat verdict changes nothing.

## 6. Rule engine
Ruleset: `{version, default:{decision,reason}, rules:[{id, priority:int, enabled:bool, text:English}]}`.
Compiled rule: `{id, when:cond, then:{decision,reason,freeze}, stop:bool}`; cond = `{fact,op,value}` | `{all:[..]}` | `{any:[..]}` | `{not:cond}`. empty all=true, empty any=false.
Order: priority ascending, ties by id ascending (code point). enabled=false -> skipped completely (do not even use its facts). A matching rule with stop=true ends evaluation; non-matching stop rule has no effect.
No match -> default decision + default reason, matched_rules [].
!! OPEN QUESTION: the PDFs do not say how decisions combine when several rules match (stop=false). Implement as ONE switch (default: most severe wins DECLINE>HOLD>APPROVE; reason_codes = reasons of matched rules in evaluation order). Night 0 cannot tell. Ask organisers / check Participant Guidelines.
Operators: eq neq gt gte lt lte in not_in contains_any is_missing. For every op except is_missing a leaf is FALSE if fact missing/null or wrong type (includes neq, not_in; a surrounding `not` turns it true). Strict types: bool is not a number; eq 1 never matches true. gt/gte/lt/lte need numeric fact AND numeric value (not bool). in/not_in: element of different type never equals; empty array: in=false, not_in=true. contains_any: NFC-normalize + lowercase both sides, substring; fact must be string; empty array false; empty-string element matches any present string. Strings compare exactly (case-sensitive).
Facts that are not in the keyword table = MISSING (rule may mention undefined windows/risk scores on purpose). Never compute them. DO NOT reject such a rule: compile it to a fact name that evaluates as missing.
Rules whose text says words like "unless" never appear. Rule text decides, never "common sense" fraud logic.

### Fact kinds
1. `event.<dotted.path>` any field of current event (absent or null = missing; "" is present). e.g. event.amount, event.rail, event.memo, event.customer.segment, event.merchant.country, event.counterparty.first_seen.
2. Built-ins (money-out only unless noted):
 - account.balance: available balance just before this event
 - txn.hour: Dhaka hour 0-23
 - txn.geo_is_home: geo == customer.home_geo (only events carrying geo: TRANSFER, MFS_CASHOUT)
 - txn.amount_pct_of_monthly_avg: floor(amount*100/max(1,avg_monthly_out))
 - TRANSFER only: counterparty.is_new (first_seen null), counterparty.first_seen_days (Dhaka calendar days between event date and first_seen; missing if null), counterparty.confirmed_fraud (bool, from FRAUD verdicts; false if none), counterparty.mins_since_beneficiary_add (floor minutes since this customer's latest BENEFICIARY_ADD with beneficiary.account_id == counterparty.account_id; missing if never)
3. Features `f.*` (see 7).

### Feature semantics
History = every valid, non-duplicate event ALREADY PROCESSED this night, in seq order, whatever its decision (declined, frozen, insufficient-funds included; lost/invalid/duplicates/given-up excluded). Features see events from before a RULES_UPDATE too. Window "W minutes before": past event ts in [t-W, t] inclusive of both ends, t = current ts. "mins since" = floor whole minutes. A past event counts only if it matches the current event on the feature's KEY (account_id / customer.id / card_id / device_id / counterparty.account_id). If the CURRENT event has no value for the key, the feature is MISSING (null). A past event lacking the key never counts. "Current event also counts if it qualifies" only where table says so (type + filter must qualify). Features computed only for events reaching the rule engine.

## 7. Keyword table: features (key in brackets; "cur" = current event counted?)
OUT = TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY.
- f.agents_90m: count DISTINCT agent_id over MFS_CASHOUT [account_id], 90m, cur counts. 0 if none.
- f.bills_20m: count BILL_PAY [account_id], 20m, cur no.
- f.card_30m / f.card_cnt_5m / f.card_count_10m / f.card_txn_15m: count CARD_TXN [card_id], windows 30/5/10/15, cur no.
- f.card_max_120m: max amount CARD_TXN [card_id] 120m, cur counts; missing if none.
- f.card_max_30m: max amount CARD_TXN [card_id] 30m, cur NO; missing if none.
- f.cash_count_60m: count MFS_CASHOUT [customer.id] 60m, cur no.
- f.cash_max_45m: max amount MFS_CASHOUT [account_id] 45m, cur no; missing if none.
- f.cashouts_10m: count MFS_CASHOUT [account_id] 10m, cur no.
- f.cp_senders_30m: DISTINCT event.account_id over TRANSFER [counterparty.account_id] 30m, cur counts.
- f.cust_amt_60m: SUM amount over TRANSFER or LOGIN [customer.id] 60m (events without amount skipped), cur no.
- f.dev_big_60m: count TRANSFER/MFS_CASHOUT [device_id] with amount>=10000, 60m, cur no. (MFS_CASHOUT has no device_id: never counts)
- f.dev_fail_30m: count LOGIN [device_id] with success==false, 30m, cur no.
- f.dev_people_60m: DISTINCT customer.id over LOGIN/TRANSFER [device_id] 60m, cur no.
- f.devices_60m: DISTINCT device_id over LOGIN [customer.id] 60m, cur no.
- f.failed_25m: count LOGIN success==false [customer.id] 25m, cur no.
- f.failed_logins_{N}m, N in 20,30,45,60: same, window N. (no other N is defined -> missing)
- f.last_memo: memo of latest earlier TRANSFER [account_id]; missing if none or that event has no memo.
- f.last_out_memo: memo of latest earlier TRANSFER/MFS_CASHOUT [account_id]; same missing rule.
- f.last_reset_method: method of latest earlier PASSWORD_RESET [customer.id]; missing if none/no method.
- f.mins_since_device_change: floor mins since latest DEVICE_CHANGE [customer.id]; missing if none.
- f.mins_since_fail: since latest LOGIN success==false [customer.id].
- f.mins_since_login: since latest LOGIN success==true [customer.id].
- f.mins_since_out: since latest OUT event [account_id].
- f.mins_since_reset: since latest PASSWORD_RESET [customer.id].
- f.mins_since_sim_swap: since latest SIM_SWAP [customer.id].
- f.new_device: new_device_id of latest DEVICE_CHANGE [customer.id]; missing if none.
- f.out_cnt_60m: count OUT [account_id] 60m, cur no.
- f.out_count_{N}m, N in 10,15,20,25,30: count OUT [account_id], cur no.
- f.out_new_sum_90m: SUM amount over earlier TRANSFER [account_id] whose counterparty.first_seen is missing/null, 90m, cur no.
- f.out_sum_30m_inc: SUM amount over OUT [account_id] 30m, cur COUNTS.
- f.out_sum_{N}m, N in 15,30,60,90: SUM amount over OUT [account_id], cur no.
- f.payers_60m: DISTINCT account_id over TRANSFER [counterparty.account_id] 60m, cur NO.
- f.senders_15m: DISTINCT account_id over TRANSFER [counterparty.account_id] 15m, cur COUNTS.
- f.senders_to_cp_60m: DISTINCT account_id over TRANSFER [counterparty.account_id] 60m, cur COUNTS.
- f.small_card_10m: count CARD_TXN [card_id] amount<=100, 10m, cur no.
- f.tr_max_60m: max amount over earlier TRANSFER [account_id] 60m, cur no; missing if none.
Near-duplicates differ ONLY in key/window/current-inclusion: map phrases carefully.

## 8. English -> keyword conventions (how the desk speaks)
Numbers always digits. Open text values in "double quotes", exact. Enum values may be plain words ("sent by RTGS", "elderly customers", "aged 60 or more" = "60+"). gte "X or more / at least X"; lte "X or less / no more than X"; gt "more than X"; lt "less than X"; neq "is not equal to / is something other than"; not = "it is not the case that ..." over the whole group; is_missing = "is missing or null"; in = "is one of", not_in = "is none of" (also single-element); contains_any = "contains any of these, ignoring case". Grouping: "both..and", "either..or", "all of these", "any one of these", spoken lists. Type named when it differs ("the number 1", "the string \"7000\""). Outcome words: approve it / hold it (for the analysts) / decline it; "as an account takeover | mule activity | a social engineering scam | card testing | a dormant reactivation | with no fraud reason"; "and freeze the account" (else freeze=false); stop: "and don't check any further rules" (stop=true) / "and keep checking the rest" (stop=false).
Every part of the condition is said, nothing extra added.

## 9. Night 0 (P-03) sanity facts
Rules R-ATO-02 (priority 10, decline ATO + freeze + stop: mins_since_sim_swap<=60 AND counterparty.is_new==true AND (event.amount>=50000 OR f.out_count_10m>=1)) and R-ATO-03 (priority 20, hold ATO, no stop: f.failed_logins_45m>=2 AND f.mins_since_sim_swap<=60). Events 3 and 4 arrive out of order [4,3]; seq 6 transfer of 15000 -> HOLD, balance_after 65000, facts {f.mins_since_sim_swap:15, counterparty.is_new:true, f.out_count_10m:0, f.failed_logins_45m:2}.
