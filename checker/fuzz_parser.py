"""Combines known comparisons with random grouping words and checks the reading.
    python checker/fuzz_parser.py [count] [seed]"""
import random, sys
from collections import Counter
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import phrasings2
from rules import R, All, Any, Not, EXACT
from rule_parser import parse_rule
from test_parser_tools import meaning

N, rnd = int(sys.argv[1]) if len(sys.argv) > 1 else 2000, random.Random(int(sys.argv[2]) if len(sys.argv) > 2 else 1)
SIMPLE = phrasings2.C[:-1]


def say(depth):
    """(text, meaning, is it a group)"""
    x = rnd.random()
    if depth == 0 or x < .35:
        return (*rnd.choice(SIMPLE), False)
    if x < .45:
        t, c, _ = say(depth - 1)
        return f"it is not the case that {t}", Not(c), False
    kind = rnd.choice(["and", "or"])
    n = 2 if x < .75 else rnd.choice([3, 4])
    parts = [say(depth - 1) for _ in range(n)]
    cond = (All if kind == "and" else Any)(*(p[1] for p in parts))
    texts = [p[0] for p in parts]
    if n == 2:
        return f"{'both' if kind == 'and' else 'either'} {texts[0]} {kind} {texts[1]}", cond, True
    word = {2: "two", 3: "three", 4: "four"}[n]
    head = rnd.choice(["all of these are true", "all of these", f"{word} things are true"] if kind == "and" else ["any one of these is true", "any one of these", "at least one of these is true"])
    if rnd.random() < .5:
        return f"{head}: {'; '.join(texts[:-1])}; {kind} {texts[-1]}", cond, True
    return f"{head}: {', '.join(texts[:-1])}, {kind} {texts[-1]}", cond, True


res, shown = Counter(), 0
for _ in range(N):
    t, c, _g = say(2)
    d, dw, r, rw, f = rnd.choice([("hold it for the analysts", "HOLD", "as an account takeover", "ACCOUNT_TAKEOVER", False), ("decline it", "DECLINE", "as card testing", "CARD_TESTING", True), ("approve it", "APPROVE", "with no fraud reason", "NONE", False)])
    stop = rnd.random() < .5
    s = "don't check any further rules" if stop else "keep checking the rest"
    fz = ", freeze the account" if f else ""
    text = rnd.choice([f"If {t}, {d} {r}{fz}, and {s}.", f"{d.capitalize()} {r}{fz} when {t}. Then {s}.", f"{d.capitalize()} {r}{fz}, and {s}, if {t}."])
    want = {"when": c, "then": {"decision": dw, "reason": rw, "freeze": f}, "stop": stop}
    got, sure = parse_rule(text)
    ok = got is not None and meaning(got) == meaning(want)
    res["right, sure" if ok and sure else "right, unsure" if ok else "WRONG, sure" if sure else "wrong, unsure" if got else "not read"] += 1
    if "--show" in sys.argv and not ok and not sure and shown < 12:
        shown += 1
        print("-", text)
        print("   got ", got and got["when"])
    if sure and not ok and shown < 4:
        shown += 1; print("WRONG AND SURE:", text, "\n   got ", got["when"], "\n   want", c)
print(dict(res))
sys.exit(bool(res["WRONG, sure"]))
