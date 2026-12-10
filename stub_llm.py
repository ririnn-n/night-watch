"""A stub LLM for the local test harness.

Set ``LLM_STUB_MODULE=stub_llm`` to use this instead of the network LLM.
It answers with a fixed HOLD rule for any rule text, so the service can be
exercised end to end without an API key.

Behaviour can be steered per test through the module-level knobs:

    STUB_DELAY_S     seconds to wait before answering (slow compile)
    STUB_FAIL        when true, answer with something that is not JSON
    STUB_RULES       {rule text: compiled rule dict} to answer precisely
"""

import asyncio
import json
import os

#: Seconds the stub waits before answering.
STUB_DELAY_S = float(os.environ.get("STUB_DELAY_S", "0"))

#: When true the stub answers with something that is not JSON.
STUB_FAIL = os.environ.get("STUB_FAIL", "") == "1"

#: Exact rule text -> the compiled rule to answer with.
STUB_RULES = {}

DEFAULT_RULE = {
    "when": {"fact": "event.amount", "op": "gte", "value": 1000},
    "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
    "stop": False,
}


async def reply(text: str) -> str:
    """Answer with the compiled rule for this rule text."""
    if STUB_DELAY_S:
        await asyncio.sleep(STUB_DELAY_S)
    if STUB_FAIL:
        return "I am afraid I cannot help with that."
    rule = STUB_RULES.get(text, DEFAULT_RULE)
    return json.dumps(rule)
