"""Compares the service's features.py with the reference engine on every payment of every test night.
Does not need rules, a server or an AI key:   python checker/compare_features.py"""
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import features   # the service's module
import nights
import oracle
import rules

names = sorted({"f." + n for n in oracle.F} | oracle.BUILTIN)
checked, wrong, examples = 0, Counter(), {}
for night in nights.build():
    events = sorted({e["seq"]: e for s in night.steps if s[0] == "send" for e in s[1]}.values(), key=lambda e: e["seq"])
    state = oracle.Night(events[0], rules.rules_of)
    for ev in events:
        answer, _ = state.expect(ev)
        if ev["type"] in oracle.MONEY_OUT:
            got = features.compute_facts(ev, state.history, names, state.balance[ev["account_id"]], confirmed_fraud=state.fraudsters)
            for n in names:
                want = state.fact(n, ev)
                checked += 1
                if type(got.get(n)) is not type(want) or got.get(n) != want:
                    wrong[n] += 1
                    examples.setdefault(n, f"{night.name} seq {ev['seq']} {ev['type']}: expected {want!r}, got {got.get(n)!r}")
        state.commit(ev, answer)
print(f"{checked} values compared, {len(names)} facts, {sum(wrong.values())} wrong")
for n, c in wrong.most_common():
    print(f"  {n}: {c} wrong, e.g. {examples[n]}")
sys.exit(bool(wrong))
