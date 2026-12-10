"""Reads every test rule with rule_parser.py and compares it with the hand translation.
    python checker/test_parser.py"""
import json, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import check, nights, oracle, rules
from rule_parser import parse_rule
from test_parser_tools import meaning
check.night0_events()
try:
    import phrasings, phrasings2  # noqa: F401  (extra wordings)
except ImportError:
    pass


good = unsure = wrong = 0
for text, want in rules.EXACT.items():
    got, sure = parse_rule(text)
    same = got is not None and meaning(got) == meaning(want)
    if same and sure: good += 1
    elif not sure:
        unsure += 1
        print(f"UNSURE ({'guess is right' if same else 'guess is wrong' if got else 'no guess'}): {text}")
        if got and not same: print("    ", json.dumps(got["when"], ensure_ascii=False))
    else:
        wrong += 1
        print(f"WRONG AND SURE: {text}\n     got  {json.dumps(got, ensure_ascii=False)}\n     want {json.dumps(want, ensure_ascii=False)}")
print(f"\n{good} right and sure, {unsure} unsure (left to the AI), {wrong} wrong and sure, of {len(rules.EXACT)}")
sys.exit(bool(wrong))
