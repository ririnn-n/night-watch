"""Deterministic reader for spoken rules (Rule Language sections 1.7 and 2).

    parse_rule(text) -> (rule, sure)

``rule`` is {"when", "then": {"decision","reason","freeze"}, "stop"} or None.
``sure`` is True only when every word was understood and exactly one reading exists.
When it is False, ask the AI translator and use ``rule`` only as a last resort.

How it works:
1. quoted values, enum words and lists become single tokens, so commas inside them are harmless;
2. the outcome phrases are cut out, what is left is the condition;
3. the condition is split on and/or in every way the grouping words allow, and a split counts
   only if each piece is one complete comparison;
4. a feature is found by its properties (what, whose, window, current event counted), not by name.
   A window the table does not have gives a fact that is always missing.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Optional

UNDEFINED = "undefined.not_in_keyword_table"
MAX_READINGS = 40

# ---------------------------------------------------------------- feature table
TR, CASH, CARD, BILL, LOGIN = "TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "LOGIN"
OUT = frozenset({TR, CASH, CARD, BILL})


def _k(*types): return frozenset(types)


#: name -> (aggregate, counted thing, types, key, window, current counts, filter)
#: A customer owns exactly one account, so "customer" and "account" are the same key here.
TABLE = {
    "f.agents_90m": ("distinct", "agent", _k(CASH), "person", 90, True, None),
    "f.bills_20m": ("count", None, _k(BILL), "person", 20, False, None),
    "f.card_30m": ("count", None, _k(CARD), "card", 30, False, None),
    "f.card_cnt_5m": ("count", None, _k(CARD), "card", 5, False, None),
    "f.card_count_10m": ("count", None, _k(CARD), "card", 10, False, None),
    "f.card_txn_15m": ("count", None, _k(CARD), "card", 15, False, None),
    "f.card_max_120m": ("max", None, _k(CARD), "card", 120, True, None),
    "f.card_max_30m": ("max", None, _k(CARD), "card", 30, False, None),
    "f.cash_count_60m": ("count", None, _k(CASH), "person", 60, False, None),
    "f.cash_max_45m": ("max", None, _k(CASH), "person", 45, False, None),
    "f.cashouts_10m": ("count", None, _k(CASH), "person", 10, False, None),
    "f.cp_senders_30m": ("distinct", "account", _k(TR), "payee", 30, True, None),
    "f.cust_amt_60m": ("sum", None, _k(TR, LOGIN), "person", 60, False, None),
    "f.dev_big_60m": ("count", None, _k(TR, CASH), "device", 60, False, ("gte", 10000)),
    "f.dev_fail_30m": ("count", None, _k(LOGIN), "device", 30, False, "failed"),
    "f.dev_people_60m": ("distinct", "customer", _k(LOGIN, TR), "device", 60, False, None),
    "f.devices_60m": ("distinct", "device", _k(LOGIN), "person", 60, False, None),
    "f.failed_25m": ("count", None, _k(LOGIN), "person", 25, False, "failed"),
    "f.out_cnt_60m": ("count", None, OUT, "person", 60, False, None),
    "f.out_new_sum_90m": ("sum", None, _k(TR), "person", 90, False, "new"),
    "f.out_sum_30m_inc": ("sum", None, OUT, "person", 30, True, None),
    "f.payers_60m": ("distinct", "account", _k(TR), "payee", 60, False, None),
    "f.senders_15m": ("distinct", "account", _k(TR), "payee", 15, True, None),
    "f.senders_to_cp_60m": ("distinct", "account", _k(TR), "payee", 60, True, None),
    "f.small_card_10m": ("count", None, _k(CARD), "card", 10, False, ("lte", 100)),
    "f.tr_max_60m": ("max", None, _k(TR), "person", 60, False, None),
}
for _n in (20, 30, 45, 60): TABLE[f"f.failed_logins_{_n}m"] = ("count", None, _k(LOGIN), "person", _n, False, "failed")
for _n in (10, 15, 20, 25, 30): TABLE[f"f.out_count_{_n}m"] = ("count", None, OUT, "person", _n, False, None)
for _n in (15, 30, 60, 90): TABLE[f"f.out_sum_{_n}m"] = ("sum", None, OUT, "person", _n, False, None)

NUMERIC = {n for n, r in TABLE.items()} | {
    "f.mins_since_device_change", "f.mins_since_fail", "f.mins_since_login", "f.mins_since_out", "f.mins_since_reset",
    "f.mins_since_sim_swap", "account.balance", "txn.hour", "txn.amount_pct_of_monthly_avg", "counterparty.first_seen_days",
    "counterparty.mins_since_beneficiary_add", "event.amount", "event.customer.account_age_days",
    "event.customer.last_active_days", "event.customer.avg_monthly_out"}
BOOLEAN = {"txn.geo_is_home", "counterparty.is_new", "counterparty.confirmed_fraud"}

# ---------------------------------------------------------------- vocabulary
# A comparison that contains any other word is not "sure".
KNOWN = set("""
a about account account's accounts across active activity actual add added adding adds ago all already also altogether amount amounts an and
any are as at attempt attempts available average bank bank's bd been before belongs beneficiary bill biller bills both by calendar came card card's cards
cash cash-out cash-outs cashout cashouts cash-out's category change changed changes clock combined come comes confirmed contains count
counted counting counts country current currently customer customer's customers date day days device device's devices did different distinct district
does done dhaka during each earlier either empty entry equal equals event event's events ever exactly failed failing fails
failure failures false far few fewer first for fraud fraudster from full gone got had has hasn't have haven't he her his highest home hour how i.e
if ignoring in included includes including incoming into is it it's its itself kind kinds known largest last lasted latest latest's leading
least left less list log logged logging login logins login's made make makes many max maximum memo memo's merchant merchant's method mfs minute minutes mode
moment money month monthly more most much never new newly no none not now null number of off old on once one ones only onto open opened or other out
outgoing over own paid password pay payee payee's payees paying payment payment's payments payments' percent percentage person place placed point prior preceding previous
previously rail rail's recent recently receiving reset resets right sale same saved saving segment sells send sender senders sending sent service set several
shows showed showing shown sim since so some something somewhere spend spending spent still string successful successfully such sum swap swapped swaps taka taking taken than that
that's the their them themselves then there they they're this those through time times to today tonight too total totals transfer transfer's transfers true type under unsuccessful
until up use used uses using usual value values was way went were what when where whether which who whole whose with without worth year years
you zero agent agent's agents city changing were made account-holder logs log-in log-ins log-in's signed sits stands stood totalled totaled totalling amounting
amounted adding up comes biggest bigger every single counted happened happens happening ask hour's reads read dhaka's written wrote text went empties replaced replacement
analysts analyst analysts' missing condition conditions met just prior's successful' works worked work financial mobile services
passed charged received receives small according inactive inactivity dormant type switched switch balance balances could moved goes cashed case risk score three things carried
made outgoing' paid' these following mode beneficiaries customer' id identifier name name's named age aged band bracket
""".split())

KIND_WORDS = [
    (TR, r"transfers?"), (CASH, r"(?:mfs )?cash-?\s?outs?"), (CARD, r"card payments?"), (BILL, r"(?:bill payments?|bills? paid|paid bills?)"),
    (LOGIN, r"(?:logins?|log-ins?)")]
_KIND = "(?:" + "|".join(p for _, p in KIND_WORDS) + ")"
_ART = r"(?:an? |the |by |any )?"
KIND_LIST = re.compile(rf"\(?\b{_ART}{_KIND}(?:(?:\s*,\s*(?:or |and )?|\s+(?:or|and)\s+){_ART}{_KIND})+\b(?! (?:rail|attempts?|memo|amount|is|was|has|happened)\b)\)?")

REASONS = {"account takeover": "ACCOUNT_TAKEOVER", "mule activity": "MULE_ACTIVITY", "social engineering scam": "SOCIAL_ENGINEERING_SCAM",
           "card testing": "CARD_TESTING", "dormant reactivation": "DORMANT_REACTIVATION"}

ENUMS = [
    ("age", "18-25", r"18-25|18 to 25|18 and 25|18 through 25"), ("age", "26-35", r"26-35|26 to 35|26 and 35|26 through 35"),
    ("age", "36-45", r"36-45|36 to 45|36 and 45|36 through 45"), ("age", "46-59", r"46-59|46 to 59|46 and 59|46 through 59"),
    ("age", "60+", r"60\+|(?<=aged )(?:60 (?:years )?or (?:more|older|over)|at least 60)|60 or older|60 years old or more"),
    ("seg", "STUDENT", r"students?"), ("seg", "SALARIED", r"salaried"), ("seg", "BUSINESS", r"business"), ("seg", "ELDERLY", r"elderly"),
    ("seg", "EXPAT_FAMILY", r"expat[_ -]famil(?:y|ies)"), ("seg", "GENERAL", r"general"),
    ("rail", "NPSB", r"npsb"), ("rail", "BEFTN", r"beftn"), ("rail", "RTGS", r"rtgs"), ("rail", "INTERNAL", r"internal"),
    ("mode", "ONLINE", r"online"), ("mode", "POS", r"pos|(?:a |the )?point[- ]of[- ]sale|in person"),
]
ENUM_FACT = {"age": "event.customer.age_band", "seg": "event.customer.segment", "rail": "event.rail", "mode": "event.entry_mode"}


class Unreadable(Exception):
    pass


# ---------------------------------------------------------------- step 1: tokens
class Tokens:
    """Holds the values that were replaced by ``«n»`` in the text."""

    def __init__(self) -> None:
        self.items: list[tuple[str, list]] = []   # (kind, values)

    def put(self, kind: str, values: list) -> str:
        self.items.append((kind, values))
        return f"«{len(self.items) - 1}»"

    def find(self, s: str) -> list[tuple[str, list]]:
        return [self.items[int(i)] for i in re.findall(r"«(\d+)»", s)]


def _merge_lists(s: str, tk: Tokens) -> str:
    """'«1», «2» or «3»' -> one list token (quoted values and enum words)."""
    run = re.compile(r"«\d+»(?:(?:\s*,\s*(?:(?:or|and) )?|\s+(?:or|and)\s+)«\d+»)+")

    def merge(m):
        got = tk.find(m.group(0))
        if len({k for k, _ in got}) != 1 or got[0][0] not in ("quote", "age", "seg", "rail", "mode"):
            return m.group(0)
        return tk.put(got[0][0], [v for _, vs in got for v in vs])
    return run.sub(merge, s)


def _tokenize(text: str) -> tuple[str, Tokens]:
    tk = Tokens()
    s = text.replace("’", "'").replace("‘", "'")
    s = re.sub(r'"([^"]*)"|“([^”]*)”', lambda m: tk.put("quote", [m.group(1) if m.group(1) is not None else m.group(2)]), s)
    s = re.sub(r"\s+", " ", s.lower()).strip()
    s = s.replace("–", "-").replace("—", ", ").replace("−", "-")
    s = re.sub(r"\(\s*(?:whether|that is|i\.e\.)[^)]*\)", " ", s)
    s = re.sub(r"the strings? («\d+»)", r"\1", s)
    s = re.sub(r",? ?\(?ignoring (?:the )?case\)?,?", " ignoring case", s)
    s = re.sub(r",? ?\(?(?:as )?(?:counted|shown|measured)? ?(?:on a (?:dhaka )?calendar|by the (?:dhaka )?(?:calendar|clock))(?: in dhaka)?\)?,?", " ", s)
    s = KIND_LIST.sub(lambda m: " " + tk.put("kinds", [t for t, p in KIND_WORDS if re.search(rf"\b{p}\b", m.group(0))]) + " ", s)
    for kind, value, pat in ENUMS:
        s = re.sub(rf"(?<![\w«-])(?:{pat})(?![\w»-])", lambda m: tk.put(kind, [value]), s)
    s = re.sub(r"(one of|none of)((?: these| the following)?(?: values| numbers)?:? )(-?\d+(?:(?:, (?:or |and )?| or | and )-?\d+)*)(?! (?:or (?:more|less)|taka|minutes))",
               lambda m: m.group(1) + m.group(2) + tk.put("numbers", [int(x) for x in re.findall(r"-?\d+", m.group(3))]), s)
    s = _merge_lists(s, tk)
    s = re.sub(r",? ?\(?((?:each )?(?:of|for) (?:at least |at most |no more than |less than |more than )?\d+ taka(?: or (?:more|less))?(?: each)?)\)?, ?", r" \1 ", s)
    s = re.sub(r"\s+", " ", s).replace(" ,", ",").strip()
    return s, tk


# ---------------------------------------------------------------- step 2: outcome
_IT = r"(?: (?:it|this|that|the (?:event|payment|transaction)|this (?:event|payment|transaction|one)))?"
DECISION = re.compile(rf"\b(approv|hold|held|declin)(?:e|ed|ing)?\b{_IT}(?: for (?:the |our )?analysts(?: to (?:review|check|look at))?)?")
REASON = re.compile(r"(?:(?:as|for|because of) )?(?:(?:an?|the|being) )?(?:suspected )?\b(" + "|".join(REASONS) + r")\b|\b(?:with|for|and give|giving) no fraud reason\b|\bno fraud reason\b")
FREEZE = re.compile(r"\bfreez(?:e|ing) (?:the|this|that|their|the customer's) account\b")
STOP = re.compile(r"\b(?:do not|don't|without) check(?:ing)? any (?:further|more|other) rules?(?: after (?:that|this|it))?\b|\bno further rules (?:are|get) checked\b")
GO_ON = re.compile(r"\bkeep(?:ing)? checking (?:the )?rest(?: of the rules)?\b|\bkeep(?:ing)? checking the (?:other|remaining) rules\b")
GLUE = (r"(?:if so|in that case|once (?:that|this|it) (?:matches|holds|happens|is true)|when (?:that|this|it) (?:matches|holds|happens|is true|is the case)|whenever (?:that|this|it) (?:matches|holds)|"
        r"if (?:that|this|it) (?:matches|holds|is true)|if (?:that|this) is the case|after (?:that|this)|either way|whether or not it matches|on a match|the rule matches|"
        r"if|when|whenever|once|where|then|and|also|but|please|as soon as|provided that|provided|given that|in case|any time|every time|should|for any event where|for an event where|so|,|;|:|\.|-|¦)")
EDGE = re.compile(rf"^\s*(?:{GLUE}(?![\w'])|[,;:.\-¦])\s*|\s*[,;:.¦]\s*$|\s*(?<![\w'])(?:{GLUE})\s*$")


def _trim(s: str) -> str:
    while True:
        t = EDGE.sub("", s, count=1).strip()
        if t == s:
            return s
        s = t


def _outcome(s: str) -> tuple[dict, bool, list[str], bool]:
    sure = True
    # "all of an empty list ..." never contains outcome words, and quoted text is already a token.
    reasons = list(REASON.finditer(s))
    if len(reasons) != 1:
        raise Unreadable("reason")
    reason = REASONS.get(reasons[0].group(1) or "", "NONE")
    s = REASON.sub(" ¦ ", s)
    stop, go_on = STOP.search(s), GO_ON.search(s)
    if bool(stop) == bool(go_on):
        raise Unreadable("stop")
    s = GO_ON.sub(" ¦ ", STOP.sub(" ¦ ", s))
    freeze = bool(FREEZE.search(s))
    s = FREEZE.sub(" ¦ ", s)
    found = list(DECISION.finditer(s))
    if len(found) != 1:
        raise Unreadable("decision")
    decision = {"approv": "APPROVE", "hold": "HOLD", "held": "HOLD", "declin": "DECLINE"}[found[0].group(1)]
    s = DECISION.sub(" ¦ ", s)
    if freeze and decision != "DECLINE":
        sure = False
    parts = [p for p in (_trim(p) for p in s.split("¦")) if p]
    return {"decision": decision, "reason": reason, "freeze": freeze}, bool(stop), parts, sure


# ---------------------------------------------------------------- step 4: one comparison
_UNIT = r"(?: (?:taka|minutes?|days?|times?|percent|years?|different|distinct|earlier|full|whole))*"
COMPARE = [
    ("neq", re.compile(r"(?:is|are|was|were) (?:not equal to|something other than|anything other than|other than|not)(?: the number)? (-?\d+)\b|does(?: not|n't) equal(?: the number)? (-?\d+)\b")),
    ("lte", re.compile(rf"\b(?:no more than|no later than|at most|not more than) (-?\d+)\b|(-?\d+){_UNIT}(?: ago)? or (?:less|fewer)\b(?! than)")),
    ("gte", re.compile(rf"\b(?:at least|no less than|no fewer than|not less than) (-?\d+)\b|(-?\d+){_UNIT}(?: ago)? or more\b(?! than)")),
    ("gt", re.compile(r"\b(?:more|greater|higher|larger) than (-?\d+)\b")),
    ("lt", re.compile(r"\b(?:less|fewer|lower|smaller) than (-?\d+)\b")),
    ("eq", re.compile(r"\b(?:(?:is|are|was|were) )?(?:exactly|equal to|equals)(?: the number)? (-?\d+)\b|\b(?:is|are|was|were)(?: the number)? (-?\d+)\b")),
]
_BEFORE = r"(?:before|prior to|preceding|leading up to|up to)(?: and including)? (?:this|it|the current|the)\b(?: (?:one|event|payment|transfer|current event|transaction|card payment|bill payment|cash-?out|mfs cash-?out))?"
WINDOW = re.compile(
    rf"(?:\b(?:in|during|over|across|from) )?(?:the |these )?(?:full |whole )?(-?\d+) minutes? (?:just |right |immediately )?{_BEFORE}"
    r"|(?:\b(?:in|during|over|across|from) )?(?:the |these )?(?:last|past|previous|preceding|prior) (-?\d+) minutes?(?: before (?:this|it)(?: (?:one|event|payment))?)?")
EXCLUDES = re.compile(r",?\s*\(?\b(?:not counting|not including|without counting|excluding|leaving out|the current (?:one|event) not counted|this (?:one|event) not counted|not counted)(?: (?:this|the current|it)\b(?: (?:one|event|payment|transfer|card payment|itself))?)?(?: itself)?\)?")
INCLUDES = re.compile(r",?\s*\(?\b(?:(?:counting|including)(?: also)? (?:this|the current|it)\b(?: (?:one|event|payment|transfer|card payment|cash-?out|mfs cash-?out))?(?: itself)?(?: too| as well| also)?|(?:with )?(?:this|the current) (?:one|event|payment|transfer)(?: is)?(?: also)? (?:included|counted|counts)(?: too| as well)?)\)?")


def _numbers(s: str) -> tuple[list[tuple[str, int, bool]], str]:
    """Every comparison with a number: (op, value, is it in Taka), and the text without them."""
    found = []
    for op, pat in COMPARE:
        while True:
            m = pat.search(s)
            if not m:
                break
            tail = s[m.end():m.end() + 6]
            money = "taka" in m.group(0) or tail.startswith(" taka")
            found.append((op, int(next(g for g in m.groups() if g is not None)), money))
            unit = " ".join(w for w in ("minutes", "minute", "days", "day", "times", "percent", "ago", "different") if re.search(rf"\b{w}\b", m.group(0)))
            s = s[:m.start()] + f" ⟨n⟩ {unit} " + s[m.end():]
    return found, re.sub(r"\s+", " ", s)


def _has(s: str, pat: str) -> bool:
    return re.search(pat, s) is not None


FAILED = r"\bfail(?:ed|s|ing|ures?)?\b|\bunsuccessful|\blogins? (?:that )?did(?:n't| not) work"
LOGINS = r"\blog(?:ged|ging|s)?[ -]?ins?\b|\blogins?\b"
LATEST = r"\b(?:latest|last|most recent|previous)\b"
PAYEE_NEW = r"never (?:yet )?(?:been )?paid|never sent|\bnew payee|payees? (?:(?:that|who|which) )?(?:is|are|was|were) (?:all )?new|first[- ]time payee|paid .*\bfor the first time|not paid .*before|n't paid .*before"


def _kinds(s: str, tk: Tokens) -> Optional[frozenset]:
    hits = [frozenset(v) for k, v in tk.find(s) if k == "kinds"]
    if hits:
        return hits[0] if len(set(hits)) == 1 else None
    if _has(s, r"\boutgoing payments?\b"):
        return OUT
    single = {t for t, p in KIND_WORDS if re.search(rf"\b{p}\b", s)}
    if _has(s, LOGINS): single.add(LOGIN)
    if _has(s, r"\bpaid (?:⟨n⟩ )?(?:\w+ )?bills?\b|\bbills\b"): single.add(BILL)
    if _has(s, r"\b(?:payments?|paid)\b") and _has(s, r"\b(?:this|same|the) card\b") and not single: single.add(CARD)
    if not single and _has(s, r"\bagents?\b"): single.add(CASH)
    if not single and _has(s, r"\bsen(?:t|d|ding)\b.*\bpayee|\bpaid\b.*\bpayee"): single.add(TR)
    return frozenset(single) if single else None


def _windowed(s: str, window: int, inc: Optional[bool], nums: list, tk: Tokens) -> tuple[str, bool, list]:
    """A count, sum, maximum or 'how many different' over a window."""
    sure, flt = True, None
    kinds = _kinds(s, tk)
    if kinds is None:
        return UNDEFINED, False, nums
    if _has(s, FAILED) and LOGIN in kinds: flt = "failed"
    elif _has(s, PAYEE_NEW): flt = "new"

    thing = None
    if _has(s, r"\b(?:different|distinct)\b"):
        m = re.search(r"\b(?:different|distinct)(?: ⟨n⟩)?(?: \w+)? (agents?|devices?|customers?|people|persons?|accounts?|senders?|payees?|merchants?|cards?)\b", s)
        if not m: return UNDEFINED, False, nums
        agg = "distinct"
        thing = {"agent": "agent", "device": "device", "customer": "customer", "people": "customer", "person": "customer",
                 "account": "account", "sender": "account"}.get(m.group(1) if m.group(1) == "people" else m.group(1).rstrip("s"), "other")
    elif _has(s, r"\b(?:largest|biggest|highest|maximum|max)\b"): agg = "max"
    elif _has(s, r"\b(?:total|totals|totall?ed|totalling|sum|add(?:s|ed|ing)? up|altogether|combined|amount(?:ed|ing) to)\b"): agg = "sum"
    else:
        agg = "count"
        money, plain = [n for n in nums if n[2]], [n for n in nums if not n[2]]
        if money and plain:
            if len(money) != 1: return UNDEFINED, False, nums
            flt, nums = (money[0][0], money[0][1]), plain
        elif money: agg = "sum"
    if agg != "count" and len(nums) > 1: return UNDEFINED, False, nums

    if _has(s, r"\b(?:on|from|with|using|through|by) (?:this|the|that) (?:very )?(?:same )?device\b|\b(?:same|this) device\b"): key = "device"
    elif thing in ("account", "customer") or _has(s, r"\bto (?:the|this) (?:very )?(?:same )?payee"): key = "payee" if thing != "customer" else "device"
    elif _has(s, r"\b(?:this|the|same|that) (?:very )?(?:same )?card\b(?! payment)"): key = "card"
    elif kinds == _k(CARD): return UNDEFINED, False, nums   # whose card payments? not said
    else: key = "person"
    if thing == "device": key = "person"

    rows = [(n, r) for n, r in TABLE.items() if r[0] == agg and r[1] == thing and r[2] == kinds and r[3] == key and r[4] == window and r[6] == flt]
    if len(rows) > 1:
        exact = [x for x in rows if x[1][5] == bool(inc)]
        sure = sure and (inc is not None or agg == "sum")
        rows = exact or rows
    if not rows:
        # Only an unknown window of a known feature is surely undefined. Anything else may be a misreading.
        family = any(r[:4] == (agg, thing, kinds, key) and r[6] == flt for r in TABLE.values())
        return UNDEFINED, sure and family, nums
    if inc is not None and rows[0][1][5] != inc:
        return UNDEFINED, False, nums
    return rows[0][0], sure, nums


def _since(s: str, tk: Tokens) -> Optional[tuple[str, bool]]:
    """Minutes since something, or days since something."""
    if _has(s, r"\bsim\b"): return "f.mins_since_sim_swap", True
    if _has(s, r"\bpassword\b"): return "f.mins_since_reset", True
    if _has(s, r"\bbeneficiar(?:y|ies)\b|\b(?:added|saved)\b.*\bpayee|\bpayee\b.*\b(?:added|saved)\b"): return "counterparty.mins_since_beneficiary_add", True
    if _has(s, r"\bdevices?\b.*\b(?:change|switch)|\b(?:change|switch).*\bdevices?\b|\bnew device\b|\bmoved\b.*\bdevice\b"): return "f.mins_since_device_change", True
    if _has(s, LOGINS):
        if _has(s, FAILED): return "f.mins_since_fail", True
        return "f.mins_since_login", _has(s, r"\bsuccess|\bworked\b")
    kinds = _kinds(s, tk)
    if kinds == OUT: return "f.mins_since_out", True
    if kinds: return UNDEFINED, True
    return None


def _subject(s: str, tk: Tokens) -> tuple[str, bool]:
    """The fact a comparison without a window talks about."""
    latest = _has(s, LATEST)
    if _has(s, r"\bscore\b"): return UNDEFINED, True      # the table has no scores of any kind
    if _has(s, r"\bmemo\b"):
        if not latest: return "event.memo", True
        kinds = _kinds(s, tk)
        if kinds == _k(TR): return "f.last_memo", True
        if kinds == _k(TR, CASH): return "f.last_out_memo", True
        return UNDEFINED, kinds is not None
    if _has(s, r"\breset\b") and _has(s, r"\bmethod|\bdone (?:by|through|with|using)|\breset (?:by|through|using)|\bhow\b"): return "f.last_reset_method", True
    if _has(s, r"\b(?:new device|device .*(?:moved|changed|switched) to)\b") and not _has(s, r"\bminutes?\b|\bago\b"): return "f.new_device", True
    if _has(s, r"\bfirst (?:ever )?paid\b|\bfirst paid\b|\bfirst payment\b"):
        return ("counterparty.first_seen_days", True) if _has(s, r"\bdays?\b") else ("event.counterparty.first_seen", _has(s, r"\bdate\b"))
    if _has(s, r"\b(?:in)?active\b|\b(?:in)?activity\b") and _has(s, r"\bdays?\b|\blast\b"): return "event.customer.last_active_days", True
    if _has(s, r"\baccount\b.*\bopen|\bopen.*\baccount\b|\baccount (?:is|was) ⟨n⟩ days") and _has(s, r"\bdays?\b|\bopened\b"): return "event.customer.account_age_days", True
    if _has(s, r"\bminutes?\b|\bago\b|\bsince\b"):
        got = _since(s, tk)
        if got: return got
        return UNDEFINED, False
    if _has(s, r"\bpercent(?:age)?\b"): return "txn.amount_pct_of_monthly_avg", _has(s, r"\baverage\b|\busual\b")
    if _has(s, r"\baverage\b.*\bmonth|\bmonthly\b|\ba month\b"): return "event.customer.avg_monthly_out", True
    if _has(s, r"\bbalance\b|\bstill spend\b|\bavailable\b"): return "account.balance", True
    if _has(s, r"\bhour\b|\bclock\b"): return "txn.hour", True
    if _has(s, r"\bconfirmed\b") and _has(s, r"\bfraud"): return "counterparty.confirmed_fraud", True
    if _has(s, PAYEE_NEW) or _has(s, r"\bpaid\b.*\bbefore\b"): return "counterparty.is_new", True
    if _has(s, r"\bhome\b|\busual (?:city|district|place)\b"):
        here = _has(s, r"\b(?:made|event|payment|transfer|cash-?out|happened|sent|took place|done|transaction)\b|\bit(?:'s| is| was)\b")
        return ("txn.geo_is_home" if here else "event.customer.home_geo"), True
    if _has(s, r"\bmerchant|\bcategory\b"):
        if _has(s, r"\bcountry\b"): return "event.merchant.country", True
        if _has(s, r"\bcategory\b|\bsells?\b|\bkind\b"): return ("event.biller_category" if _has(s, r"\bbill") else "event.merchant.category"), True
        return "event.merchant.id", _has(s, r"\bid(?:entifier)?\b")
    if _has(s, r"\bbill(?:er|s)?\b"): return "event.biller_category", True
    if _has(s, r"\bpayee|\breceiving\b"):
        if _has(s, r"\bbank\b"): return "event.counterparty.bank", True
        if _has(s, r"\bname\b|\bnamed\b"): return "event.counterparty.name", True
        return "event.counterparty.account_id", _has(s, r"\baccount\b")
    if _has(s, r"\bagent\b"): return "event.agent_id", True
    if _has(s, r"\bcard used\b|\bthe card\b"): return "event.card_id", True
    if _has(s, r"\bdevice\b"): return "event.device_id", not latest
    if _has(s, r"\brail\b"): return "event.rail", True
    if _has(s, r"\bsegment\b"): return "event.customer.segment", True
    if _has(s, r"\bage (?:band|bracket)\b|\baged\b"): return "event.customer.age_band", True
    if _has(s, r"\bentry mode\b|\bhow the card was used\b"): return "event.entry_mode", True
    if _has(s, r"\bplace\b|\bcity\b|\bdistrict\b|\bwhere\b|\bmade (?:in|from)\b"): return "event.geo", True
    if _has(s, r"\bamount\b|\btaka\b|\bworth\b"): return "event.amount", True
    if _has(s, r"\bthis (?:payment|transfer|transaction|cash-?out|card payment|bill payment) (?:is|was) (?:for|of)\b"): return "event.amount", True
    if _has(s, r"\baccount\b"): return "event.account_id", _has(s, r"\baccount is\b")
    return UNDEFINED, False


JOINED = re.compile(r";|, (?:and|or|but|plus)\b|\band (?:it|it's|the|this|their|they|both|either|any|all|on top|also)\b|\bor (?:it|it's|the amount|either|both)\b")


def _comparison(s: str, tk: Tokens) -> Optional[tuple[dict, bool]]:
    """Read ``s`` as exactly one comparison. None when it is not one."""
    original, sure = s, True
    if len(s) < 6 or _has(s, r"^(?:or|and)\b"):
        return None
    if _has(s, r"\ban? empty list\b|\bempty list of\b"):
        if _has(s, r"\bconditions?\b"):
            if _has(s, r"^(?:that )?(?:all|every)\b"): return {"all": []}, True
            if _has(s, r"^(?:that )?(?:any|at least one|one)\b"): return {"any": []}, True
            return None
        op = "contains_any" if "contains" in s else "not_in" if "none of" in s else "in" if "one of" in s else None
        if op is None: return None
        head = s.split("contains")[0] if op == "contains_any" else re.split(r"\b(?:none|one) of\b", s)[0]
        fact, ok = _subject(head, tk)
        return {"fact": fact, "op": op, "value": []}, ok

    inc = None
    if EXCLUDES.search(s): inc, s = False, EXCLUDES.sub(" ~ ", s)
    elif INCLUDES.search(s): inc, s = True, INCLUDES.sub(" ~ ", s)
    wins = list(WINDOW.finditer(s))
    if len(wins) > 1: return None
    window = int(wins[0].group(1) or wins[0].group(2)) if wins else None
    if wins: s = s[:wins[0].start()] + " ~ " + s[wins[0].end():]
    s = re.sub(r"\s+", " ", re.sub(r"(?:\s*,)?\s*~(?:\s*,)?", " ", s))      # commas that only set off a removed phrase
    if "," in s.strip(" ,"): return None                                    # a comma means two things
    if JOINED.search(s) or re.search(r":(?!\s*«)", s): return None      # a heading is not part of a comparison
    if _has(s, r"\bit is not the case\b|\bboth\b|\beither\b"): return None

    missing = _has(s, r"\b(?:is|are) (?:missing|null)(?: or (?:missing|null))?\b")
    s2 = re.sub(r"\b(?:is|are) (?:missing|null)(?: or (?:missing|null))?\b", " ", s)
    nums, rest = _numbers(s2)
    rest = re.sub(r"\s+", " ", rest).strip()
    values = [(k, v) for k, v in tk.find(rest) if k != "kinds"]
    words = re.sub(r"«\d+»|⟨n⟩|[^\w' .+-]", " ", original)
    words = WINDOW.sub(" ", INCLUDES.sub(" ", EXCLUDES.sub(" ", words)))
    if any(w.strip(".'-") not in KNOWN and w not in KNOWN and not re.fullmatch(r"-?\d+", w) for w in words.split() if w.strip(".'-")): sure = False
    if _has(re.sub(r"«\d+»", "", rest), r"\d"): sure = False           # a number nobody explained

    if len(values) > 1 or sum((missing, bool(values), bool(nums))) > 1 and not (values and values[0][0] in ("mode", "seg") and nums):
        return None
    boolean = re.search(r"\b(?:is|equals?|equal to|is equal to|=) (true|false)\b|\bis(?: not equal to| something other than) (true|false)\b", s)
    negated = _has(s, r"\bnot equal to\b|\bother than\b|\bnot\b|n't\b")

    # -- values: quoted text, enum words, number lists
    if values:
        kind, vals = values[0]
        if nums: return None
        if _has(rest, r"\bcontains?\b"): op = "contains_any"
        elif _has(rest, r"\bnone of\b"): op = "not_in"
        elif _has(rest, r"\bone of\b"): op = "in"
        elif _has(rest, r"\bnot equal to\b|\bother than\b|\bis not\b|\bisn't\b"): op = "neq"
        else: op = "eq" if len(vals) == 1 else "in"
        if kind in ENUM_FACT:
            head = re.sub(r"«\d+»", "", rest)
            if not _has(head, r"\b(?:is|are|was|were|it's|sent|made|used|by|over|through|customers?|aged|belongs|for)\b"): return None
            fact = ENUM_FACT[kind]
            if kind == "rail" and _has(head, r"\bat least\b|\bpayee"): sure = False
        else:
            subject = re.sub(r"«(\d+)»", lambda m: m.group(0) if tk.items[int(m.group(1))][0] == "kinds" else "", rest)
            fact, ok = _subject(subject, tk) if window is None else (UNDEFINED, False)
            sure = sure and ok
        if op == "contains_any" and not _has(rest, r"\bignoring case\b"): sure = False
        return {"fact": fact, "op": op, "value": vals if op in ("in", "not_in", "contains_any") else vals[0]}, sure

    # -- windowed features
    if window is not None:
        fact, ok, nums = _windowed(rest, window, inc, nums, tk)
        if missing: return {"fact": fact, "op": "is_missing"}, sure and ok
        if len(nums) != 1:
            if not nums and fact != UNDEFINED and _has(rest, r"\b(?:any|has|have|had|was|were|at all)\b"):
                return {"fact": fact, "op": "gte", "value": 1}, False
            return None
        return {"fact": fact, "op": nums[0][0], "value": nums[0][1]}, sure and ok

    if len(nums) > 1: return None
    if missing:
        fact, ok = _subject(rest, tk)
        return {"fact": fact, "op": "is_missing"}, sure and ok
    if nums:
        op, value, _ = nums[0]
        fact, ok = _subject(rest, tk)
        if fact == UNDEFINED and not ok and not _has(rest, r"\w{3}"): return None
        if fact == "event.amount" and _has(rest, r"\bit(?:'s| is)\b.*\b(?:transfer|payment|cash-?out)\b"): sure = False
        if fact not in NUMERIC and fact not in BOOLEAN and fact != UNDEFINED: sure = sure and _has(original, r"\bthe number\b")
        if fact in BOOLEAN and not _has(original, r"\bthe number\b"): return None
        return {"fact": fact, "op": op, "value": value}, sure and ok
    if boolean:
        fact, ok = _subject(re.sub(r"\b(?:true|false)\b", "", s), tk)
        return {"fact": fact, "op": "neq" if boolean.group(2) else "eq", "value": (boolean.group(1) or boolean.group(2)) == "true"}, sure and ok

    # -- plain statements
    if _has(s, r"\bconfirmed\b") and _has(s, r"\bfraud"):
        return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": not _has(s, r"\bnot\b|n't\b|\bnever\b")}, sure
    if _has(s, PAYEE_NEW):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}, sure
    if _has(s, r"\bpaid\b.*\bbefore\b") and _has(s, r"\bpayee\b"):
        return {"fact": "counterparty.is_new", "op": "eq", "value": False}, sure
    if _has(s, r"\bhome (?:district|city|place|area)\b|\busual (?:city|district|place)\b") and not latest_word(s):
        away = _has(s, r"\bnot\b|n't\b|\bother than\b|\boutside\b|\baway from\b|\bdifferent\b")
        return {"fact": "txn.geo_is_home", "op": "eq", "value": not away}, sure
    kinds = _kinds(s, tk)
    if kinds and re.fullmatch(r"(?:that )?(?:it's|it is|this is|this event is|the event is|the event's type is|the event type is|(?:the|this) (?:payment|transaction) is)(?: either)? (?:(?:an?|any) )?(?:outgoing )?(?:mfs cash-?out|transfer|card payment|bill payment|payment|«\d+»)(?: payment)?", s.strip(" ,.")):
        types = [t for t in (TR, CASH, CARD, BILL, LOGIN) if t in kinds]
        return ({"fact": "event.type", "op": "eq", "value": types[0]} if len(types) == 1 else {"fact": "event.type", "op": "in", "value": types}), sure and not negated
    return None


def latest_word(s: str) -> bool:
    return _has(s, LATEST)


# ---------------------------------------------------------------- step 3: grouping
NOT_A_JOIN = r"(?!(?:(?:more|less|fewer)\b(?! than)|(?:older|null|missing)\b))"   # "50000 or more" is not two things
COUNT_WORD = r"(?:two|three|four|five|six|\d+)"
ALL_LIST = re.compile(rf"^(?:that )?(?:all of (?:these|the following|this)(?: (?:things|conditions))?(?: (?:are|is|must be|hold|come))?(?: true| met| together)*|(?:all )?{COUNT_WORD} (?:things|conditions)(?: (?:are|all|must|come|hold|is|be|true|together|met|at once|apply))*|(?:all|both) of (?:these|the following)(?: (?:things|conditions))?(?: (?:are|hold|is|must be))?(?: true| met)?|both of these(?: are true| hold)?)\s*:\s*")
ANY_LIST = re.compile(r"^(?:that )?(?:(?:any|at least) one of (?:these|the following)(?: (?:things|conditions|two|three|four))*(?: (?:is|are|holds?))?(?: true| met)?|any of (?:these|the following)(?: (?:is|are|holds?))?(?: true| met)?|either of (?:these|the following)(?: (?:is|are|holds?))?(?: true| met)?|one of (?:these|the following) (?:is true|holds))\s*:\s*")
NOT = re.compile(r"^(?:that )?(?:it is|it's) not the case that ")
LEAD = re.compile(r"^(?:(?:and |but |or )?(?:on top of (?:both of |all of )?(?:that|this|those|these)|in addition(?: to (?:that|this|those))?|also|as well|at the same time|besides(?: that)?|additionally|moreover|if|when|that)\s*,?\s+)+")


def _key(c: Any) -> str: return repr(c)


def _join(kind: str, parts: tuple) -> dict:
    flat = []
    for p in parts:
        flat += p[kind] if set(p) == {kind} and p[kind] else [p]
    return {kind: flat} if len(flat) > 1 else flat[0]


class Reader:
    """All readings of a condition. A reading is (condition, sure)."""

    def __init__(self, tk: Tokens) -> None:
        self.tk = tk
        self.atom = lru_cache(None)(self._atom)
        self.items = lru_cache(None)(self._items)

    @staticmethod
    def _unique(found: list) -> tuple:
        best: dict = {}
        for c, ok in found:
            k = _key(c)
            if k not in best or ok and not best[k][1]: best[k] = (c, ok)
        return tuple(best.values())[:MAX_READINGS]

    def _atom(self, s: str) -> tuple:
        """One comparison, one negation, or one group that announces itself."""
        s = LEAD.sub("", s.strip(" ,;.")).strip(" ,;.")
        if not s: return ()
        m = NOT.match(s)
        if m: return self._unique([({"not": c}, ok) for c, ok in self.atom(s[m.end():])])
        for head, kind, word in ((ALL_LIST, "all", "and"), (ANY_LIST, "any", "or")):
            m = head.match(s)
            if m: return self._unique([(_join(kind, t), ok) for t, ok in self.items(s[m.end():], word) if len(t) > 1])
        for lead, kind, word in (("both ", "all", "and"), ("either ", "any", "or")):
            if s.startswith(lead):
                body, found = s[len(lead):], []
                for m in re.finditer(rf"[,;]? {word} {NOT_A_JOIN}", body):
                    for a, ok1 in self.atom(body[:m.start()]):
                        for b, ok2 in self.atom(body[m.end():]):
                            found.append((_join(kind, (a, b)), ok1 and ok2))
                if found: return self._unique(found)
                return self._unique([(_join(kind, t), ok) for t, ok in self.items(body, word) if len(t) > 2])
        got = _comparison(s, self.tk)
        return (got,) if got else ()

    def _items(self, s: str, word: str) -> tuple:
        """Ways to read ``s`` as a list joined by commas or ``word``."""
        found = [((c,), ok) for c, ok in self.atom(s)]
        other = "or" if word == "and" else "and"
        for m in re.finditer(rf"\s*[,;]\s*(?:{word} )?| {word} {NOT_A_JOIN}", s):
            if not m.start() or re.match(rf"{other} ", s[m.end():]): continue
            left = self.atom(s[:m.start()])
            if not left: continue
            for rest, ok2 in self.items(s[m.end():], word):
                found += [((c,) + rest, ok and ok2) for c, ok in left]
        best = {}
        for t, ok in found:
            k = repr(t)
            if k not in best or ok and not best[k][1]: best[k] = (t, ok)
        return tuple(best.values())[:MAX_READINGS]

    def read(self, s: str) -> tuple:
        found = list(self.atom(s))
        s = LEAD.sub("", s)
        if ALL_LIST.match(s) and found: return self._unique(found)      # the heading covers everything after it
        for word, kind in (("and", "all"), ("or", "any")):
            if not re.search(rf"\b{word} {NOT_A_JOIN}", s): continue
            found += [(_join(kind, t), ok) for t, ok in self.items(s, word) if len(t) > 1]
        return self._unique(found)


# ---------------------------------------------------------------- entry point
def parse_rule(text: str) -> tuple[Optional[dict], bool]:
    try:
        s, tk = _tokenize(text)
        then, stop, parts, sure = _outcome(s)
        if not parts: return None, False
        reader = Reader(tk)
        readings = reader.read(parts[0]) if len(parts) == 1 else ()
        if not readings and len(parts) > 1:          # the outcome may sit between two halves
            readings = tuple((c, False) for c, _ in reader.read(", and ".join(parts)))
    except (Unreadable, RecursionError):
        return None, False
    if not readings: return None, False
    certain = [c for c, ok in readings if ok]
    when = certain[0] if certain else readings[0][0]
    return {"when": when, "then": then, "stop": stop}, bool(sure and len(certain) == 1 and len(readings) == 1)


if __name__ == "__main__":
    import json, sys
    for line in sys.argv[1:] or sys.stdin:
        rule, certain = parse_rule(line.strip())
        print(("SURE   " if certain else "UNSURE ") + json.dumps(rule, ensure_ascii=False))
