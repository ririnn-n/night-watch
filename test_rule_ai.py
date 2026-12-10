"""Checks the optional AI backup with a fake model:   python test_rule_ai.py"""
import asyncio, json, time
import rule_ai, rule_engine

GOOD = {"when": {"fact": "undefined", "op": "gte", "value": 3}, "then": {"decision": "HOLD", "reason": "NONE", "freeze": False}, "stop": False}
ODD = "If the moon looks quite full, hold it with no fraud reason and keep checking the rest."
SURE = "If the amount is 5 Taka or more, hold it with no fraud reason and keep checking the rest."


def run(reply, *texts):
    calls = []
    async def fake(text):
        calls.append(text)
        return await reply()
    rule_engine._cache.clear()
    rule_engine.ai_translate = fake
    rule_engine.AI_TIMEOUT_S = 0.3
    start = time.time()
    async def both():      # two nights ask for the same ruleset at once
        ruleset = {"rules": [{"enabled": True, "text": t} for t in texts] + [{"enabled": False, "text": "off"}]}
        await asyncio.gather(rule_engine.prepare(ruleset), rule_engine.prepare(ruleset))
    asyncio.run(both())
    return calls, rule_engine.compiled(texts[0]), time.time() - start


async def good(): return rule_ai.read_reply("Here it is: ```json\n" + json.dumps(GOOD) + "\n```")
async def slow(): await asyncio.sleep(5)
async def broken(): return rule_ai.read_reply("sorry, I cannot")
async def wrong_shape(): return rule_ai.read_reply('{"when": {"fact": "x", "op": "about"}, "then": {}, "stop": 1}')

never = {"any": []}
calls, rule, _ = run(good, ODD);          assert calls == [ODD] and rule == GOOD, "one shared call, its answer used"
calls, rule, _ = run(good, SURE);         assert calls == [] and rule["when"]["value"] == 5, "a sure rule never asks"
calls, rule, took = run(slow, ODD);       assert rule["when"] == never and took < 2, "a slow model is cut off"
for bad in (broken, wrong_shape):
    calls, rule, _ = run(bad, ODD);       assert rule["when"] == never, "a bad answer falls back"
assert "f.senders_to_cp_60m" in rule_ai._system_prompt()
print("rule_ai: all checks passed")
