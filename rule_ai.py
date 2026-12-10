"""Optional AI backup for rule texts that ``rule_parser`` is not sure about.

Off unless LLM_API_KEY and LLM_MODEL are set. Uses any OpenAI-compatible chat completions endpoint
(LLM_BASE_URL). On any problem it returns None or raises, and ``rule_engine`` uses the parser's guess.
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.request
from pathlib import Path
from typing import Any, Optional

API_KEY = os.environ.get("LLM_API_KEY", "")
MODEL = os.environ.get("LLM_MODEL", "")
BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
REQUEST_TIMEOUT_S = 4.5

OPERATORS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING", "DORMANT_REACTIVATION", "NONE"}


def _system_prompt() -> str:
    spec = (Path(__file__).resolve().parent / "SPEC.md").read_text(encoding="utf-8")
    language = spec[spec.index("## 6. Rule engine"):spec.index("## 9. Night 0")]
    return (
        "You translate one spoken fraud rule into JSON. Reply with one JSON object and nothing else:\n"
        '{"when": condition, "then": {"decision": ..., "reason": ..., "freeze": true|false}, "stop": true|false}\n'
        'A condition is {"fact","op","value"}, {"all":[...]}, {"any":[...]} or {"not": condition}.\n'
        "Translate exactly what is said: add nothing and leave nothing out. Use only facts listed below. "
        'If the rule mentions something the list does not define (another window, a risk score), use the fact name "undefined" '
        "and keep the operator and value. Never substitute a similar fact.\n\n" + language)


def check_condition(c: Any, depth: int = 0) -> None:
    """Raise ValueError unless ``c`` is a well-formed condition."""
    if not isinstance(c, dict) or depth > 12:
        raise ValueError("bad condition")
    if set(c) in ({"all"}, {"any"}):
        (children,) = c.values()
        if not isinstance(children, list):
            raise ValueError("a group needs a list")
        for child in children:
            check_condition(child, depth + 1)
    elif set(c) == {"not"}:
        check_condition(c["not"], depth + 1)
    else:
        if not isinstance(c.get("fact"), str) or c.get("op") not in OPERATORS or set(c) - {"fact", "op", "value"}:
            raise ValueError("bad comparison")
        if c["op"] != "is_missing" and "value" not in c:
            raise ValueError("comparison without a value")
        if c["op"] in ("in", "not_in", "contains_any") and not isinstance(c["value"], list):
            raise ValueError("list operator without a list")


def read_reply(text: str) -> dict:
    """The checked rule inside a model reply, which may be wrapped in other text."""
    rule = json.loads(text[text.index("{"):text.rindex("}") + 1])
    check_condition(rule["when"])
    then = rule["then"]
    freeze = then.get("freeze", False)
    if then["decision"] not in DECISIONS or then["reason"] not in REASONS or not isinstance(freeze, bool) or not isinstance(rule["stop"], bool):
        raise ValueError("bad outcome")
    return {"when": rule["when"], "then": {"decision": then["decision"], "reason": then["reason"], "freeze": freeze}, "stop": rule["stop"]}


def _post(text: str) -> str:
    body = {"model": MODEL, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": _system_prompt()}, {"role": "user", "content": text}]}
    request = urllib.request.Request(
        f"{BASE_URL}/chat/completions", json.dumps(body).encode(),
        {"Content-Type": "application/json", "Authorization": f"Bearer {API_KEY}"})
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as reply:
        return json.load(reply)["choices"][0]["message"]["content"]


async def _translate(text: str) -> Optional[dict]:
    return read_reply(await asyncio.to_thread(_post, text))


#: None switches the backup off.
translate = _translate if API_KEY and MODEL else None
