# Night Watch checker

Tests our Night Watch service by playing 20 nights against it and comparing every graded field.
Needs only Python 3.9 or newer. Nothing to install.

    python check.py http://localhost:8000                  # everything, about 20 seconds
    python check.py http://localhost:8000 --only night0    # start here
    python check.py http://localhost:8000 --only rush --max 5
    python check.py https://OUR-LIVE-URL                   # after deploying

| Night | What it tests |
|---|---|
| night0 | the official practice night |
| ledger, capacity | balances, holds, verdicts, freezes, hold capacity per hour |
| rush1, rush2 | 30 requests at once, shuffled, with duplicates |
| messy | out of order, lost, late, duplicate and changed events, also around a rules update |
| gaps0-3 | several lost events in one wave |
| validation | 400 errors |
| features0-6 | every feature and built-in fact in the keyword table |
| language | empty lists, wrong types, undefined facts, Bangla, priority ties, stop |
| multi | several rules matching at once |

## Reading failures

- Fix in this order: night0, validation, ledger, capacity, messy, rush, features, language.
- `fact ...: got <absent>` usually means the English rule was translated to the wrong keyword.
  The exact meaning of every test rule is in `rules.py`.
- "NOT COUNTED" lines are cases the PDFs do not define (several rules match with different outcomes).
- All nights start together, so about 80 rules get compiled at once. If the AI provider rate-limits, use `--only`.
- After a wrong answer the checker continues from the service's own answer, as the real grader does.

## Facts only

`python checker/compare_features.py` compares `features.py` with the reference engine. No server or AI key needed.

## Rule reading only

`python checker/test_parser.py` compares `rule_parser.py` with the hand translations in `rules.py`, `phrasings.py` and `phrasings2.py`.
`python checker/fuzz_parser.py 1500 1` does the same for random nested rules (count, seed).
"Wrong and sure" must always be 0.

## Files

- `oracle.py`: reference engine written from the PDFs
- `rules.py`: English test rules with their exact meaning. Do not copy these into the service.
- `nights.py`: the test nights
- `practice_server.py`: local server for testing the checker itself. Not for submission; it cannot read new English.
