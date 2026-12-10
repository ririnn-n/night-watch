"""Rule compilation and evaluation for Night Watch (SPEC.md sections 6-8).

An English rule is turned into a JSON condition tree by an LLM.  The model is
asked for JSON only and its answer is validated structurally before use.

Compilation happens AHEAD of the rule's turn: when a valid SESSION_START or
RULES_UPDATE arrives, all of its enabled rules are compiled immediately, in
parallel, even if earlier seqs are still missing.  The compiled result is
applied only when that event reaches its turn.

Three operational rules:

* results are cached by the exact rule text, and simultaneous requests for
  the same text share one LLM call;
* the total compile time of one ruleset is capped at 5 seconds including one
  retry, after which the ruleset is rejected with 422 COMPILATION_FAILED;
* a fact name that is not in the keyword table is never rejected.  It
  compiles to a fact that evaluates as missing.

The evaluator's multi-match policy sits behind one switch,
:data:`MULTI_MATCH_POLICY`.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

# --------------------------------------------------------------------------
# Configuration (from the environment)
# --------------------------------------------------------------------------

#: API key for the LLM provider.
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")

#: Model name for the LLM provider.
LLM_MODEL = os.environ.get("LLM_MODEL", "")

#: Base URL of an OpenAI-compatible chat completions endpoint.
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")

#: Total time budget for compiling one ruleset, including one retry.
COMPILE_TIMEOUT_S = float(os.environ.get("LLM_COMPILE_TIMEOUT_S", "5"))

#: Per-request timeout for one LLM call.
LLM_REQUEST_TIMEOUT_S = float(os.environ.get("LLM_REQUEST_TIMEOUT_S", "4"))

#: Seconds the compiled rule may wait for the session to reach its turn.
RULE_APPLY_TIMEOUT_S = float(os.environ.get("RULE_APPLY_TIMEOUT_S", "6"))

#: Test seam.  When this names a python module with a ``reply(text)``
#: callable, that module is used instead of the network LLM.  Used by the
#: local test harness; unset in production.
LLM_STUB_MODULE = os.environ.get("LLM_STUB_MODULE", "")


def _stub_client() -> Optional["LLMClient"]:
    """Build a client backed by the stub module, if one is configured."""
    if not LLM_STUB_MODULE:
        return None
    import importlib

    try:
        module = importlib.import_module(LLM_STUB_MODULE)
    except Exception:
        return None
    reply = getattr(module, "reply", None)
    if reply is None:
        return None

    async def transport(body: dict) -> str:
        user = body["messages"][-1]["content"]
        text = user.split("Rule:\n", 1)[-1]
        result = reply(text)
        if asyncio.iscoroutine(result):
            result = await result
        return result

    return LLMClient(transport=transport)


# --------------------------------------------------------------------------
# Multi-match policy
# --------------------------------------------------------------------------

#: The one switch for how several matching rules combine (SPEC section 6).
#:
#: ``"most_severe"``  DECLINE > HOLD > APPROVE (the documented default).
#: ``"first_match"``  the first matching rule in evaluation order wins.
#:
#: The PDFs do not define this; the organisers left it as an open question.
MULTI_MATCH_POLICY = "most_severe"

#: Decision severity, used by the ``most_severe`` policy.
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}

DECISIONS = ("APPROVE", "HOLD", "DECLINE")

REASONS = (
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
)


# --------------------------------------------------------------------------
# The prompt
# --------------------------------------------------------------------------

SYSTEM_PROMPT = """\
You translate a spoken fraud rule into a JSON condition tree.

Reply with JSON only. No prose, no markdown fence, no explanation.

The JSON must be exactly one object with these keys:
  "when": the condition tree
  "then": an object with "decision", "reason" and "freeze"
  "stop": true or false

The condition tree is one of:
  {"fact": "<name>", "op": "<operator>", "value": <value>}
  {"all": [ <condition>, ... ]}
  {"any": [ <condition>, ... ]}
  {"not": <condition>}

Operators: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing.
  - "is_missing" takes no "value" key.
  - "in" and "not_in" take a list of values.
  - "contains_any" takes a list of strings.

Fact names:
  - event.<dotted.path> for any field of the event, for example
    event.amount, event.rail, event.customer.segment, event.memo.
  - account.balance, txn.hour, txn.geo_is_home, txn.amount_pct_of_monthly_avg
  - counterparty.is_new, counterparty.first_seen_days,
    counterparty.confirmed_fraud, counterparty.mins_since_beneficiary_add
  - f.<feature> such as f.out_count_10m, f.failed_logins_45m,
    f.mins_since_sim_swap, f.senders_15m, f.card_max_120m.
Never invent a fact name that is not of one of these shapes. If the rule
mentions something that does not map to a known fact, use the closest event
path or leave the condition out. Never reject the rule.

"then":
  - "decision" is APPROVE, HOLD or DECLINE.
  - "reason" is one of ACCOUNT_TAKEOVER, MULE_ACTIVITY,
    SOCIAL_ENGINEERING_SCAM, CARD_TESTING, DORMANT_REACTIVATION, NONE.
  - "freeze" is true only when the rule says to freeze the account.

"stop" is true when the rule says not to check any further rules, false when
it says to keep checking the rest.

Say the whole condition. Add nothing that is not said.
"""


# --------------------------------------------------------------------------
# Structural validation of a compiled rule
# --------------------------------------------------------------------------


class CompileError(ValueError):
    """Raised when a rule cannot be compiled into a usable condition tree."""


def _check_condition(cond: Any, depth: int = 0) -> None:
    """Validate the shape of a condition tree.  Raises CompileError."""
    if depth > 20:
        raise CompileError("condition nested too deeply")
    if not isinstance(cond, dict):
        raise CompileError("condition must be an object")

    keys = set(cond)
    if "all" in cond or "any" in cond:
        if keys - {"all", "any"}:
            raise CompileError("a grouping must have only all or any")
        branch = "all" if "all" in cond else "any"
        children = cond[branch]
        if not isinstance(children, list):
            raise CompileError(f"{branch} must be a list")
        for child in children:
            _check_condition(child, depth + 1)
        return

    if "not" in cond:
        if keys - {"not"}:
            raise CompileError("a not must have only not")
        _check_condition(cond["not"], depth + 1)
        return

    if keys - {"fact", "op", "value"}:
        raise CompileError(f"unexpected keys in a leaf: {sorted(keys)}")
    fact = cond.get("fact")
    op = cond.get("op")
    if not isinstance(fact, str) or not fact:
        raise CompileError("fact must be a non-empty string")
    if op not in ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in",
                  "contains_any", "is_missing"):
        raise CompileError(f"unknown operator {op!r}")

    if op == "is_missing":
        if "value" in cond:
            raise CompileError("is_missing must not have a value")
        return

    if "value" not in cond:
        raise CompileError(f"operator {op} needs a value")
    value = cond["value"]
    if op in ("in", "not_in", "contains_any"):
        if not isinstance(value, list):
            raise CompileError(f"operator {op} needs a list value")
        if op == "contains_any" and any(not isinstance(v, str) for v in value):
            raise CompileError("contains_any needs a list of strings")
    elif op in ("gt", "gte", "lt", "lte"):
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise CompileError(f"operator {op} needs a numeric value")
    # eq and neq accept any scalar.


def validate_ruleset(ruleset: Any) -> list[dict]:
    """Check the shape of a ruleset and return its enabled rules.

    This is a structural check of the ruleset itself, done before any LLM
    call.  A ruleset that is not shaped like a ruleset cannot be compiled,
    so it is rejected with 422 COMPILATION_FAILED.

    Only the *structure* is checked.  The default decision must be one the
    pipeline can act on (the engine branches on it), but the default reason
    is taken as given: the ruleset is an input, and the checker treats its
    default reason as an opaque string (see checker/oracle.py).  Rejecting an
    unfamiliar reason code here would refuse a ruleset the engine can serve
    perfectly well.
    """
    if not isinstance(ruleset, dict):
        raise CompileError("a ruleset must be an object")
    rules = ruleset.get("rules")
    if not isinstance(rules, list):
        raise CompileError("ruleset.rules must be a list")

    default = ruleset.get("default")
    if not isinstance(default, dict):
        raise CompileError("ruleset.default must be an object")
    decision = default.get("decision")
    if decision not in DECISIONS:
        raise CompileError(f"bad default decision {decision!r}")
    reason = default.get("reason")
    if not isinstance(reason, str) or not reason:
        raise CompileError("ruleset.default.reason must be a non-empty string")

    enabled: list[dict] = []
    for rule in rules:
        if not isinstance(rule, dict):
            raise CompileError("a rule must be an object")
        rule_id = rule.get("id")
        if not isinstance(rule_id, str) or not rule_id:
            raise CompileError("rule.id must be a non-empty string")
        priority = rule.get("priority")
        if not isinstance(priority, int) or isinstance(priority, bool):
            raise CompileError(f"rule {rule_id} priority must be an integer")
        enabled_flag = rule.get("enabled")
        if not isinstance(enabled_flag, bool):
            raise CompileError(f"rule {rule_id} enabled must be a boolean")
        text = rule.get("text")
        if not isinstance(text, str) or not text.strip():
            raise CompileError(f"rule {rule_id} text must be a non-empty string")
        if enabled_flag:
            enabled.append(rule)
    return enabled


def validate_compiled(rule: Any) -> dict:
    """Validate one compiled rule and return it in canonical form."""
    if not isinstance(rule, dict):
        raise CompileError("a compiled rule must be an object")
    if "when" not in rule or "then" not in rule:
        raise CompileError("a compiled rule needs when and then")

    _check_condition(rule["when"])

    then = rule["then"]
    if not isinstance(then, dict):
        raise CompileError("then must be an object")
    decision = then.get("decision")
    if decision not in DECISIONS:
        raise CompileError(f"bad decision {decision!r}")
    reason = then.get("reason")
    if reason not in REASONS:
        raise CompileError(f"bad reason {reason!r}")
    freeze = then.get("freeze", False)
    if not isinstance(freeze, bool):
        raise CompileError("freeze must be a boolean")

    stop = rule.get("stop", False)
    if not isinstance(stop, bool):
        raise CompileError("stop must be a boolean")

    return {
        "when": rule["when"],
        "then": {"decision": decision, "reason": reason, "freeze": freeze},
        "stop": stop,
    }


# --------------------------------------------------------------------------
# The LLM client
# --------------------------------------------------------------------------


def facts_read(cond: dict) -> set[str]:
    """The fact names a condition tree reads."""
    if "all" in cond:
        out: set[str] = set()
        for child in cond["all"]:
            out |= facts_read(child)
        return out
    if "any" in cond:
        out = set()
        for child in cond["any"]:
            out |= facts_read(child)
        return out
    if "not" in cond:
        return facts_read(cond["not"])
    return {cond["fact"]}


class LLMClient:
    """Talks to an OpenAI-compatible chat completions endpoint.

    The class is deliberately small and injectable: ``transport`` is an
    async callable taking the request body and returning the assistant's
    message content.  Tests replace it with a stub.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout_s: Optional[float] = None,
        transport: Optional[Callable[[dict], Any]] = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else LLM_API_KEY
        self.model = model if model is not None else LLM_MODEL
        self.base_url = (base_url if base_url is not None else LLM_BASE_URL).rstrip("/")
        self.timeout_s = timeout_s if timeout_s is not None else LLM_REQUEST_TIMEOUT_S
        self.transport = transport

    # -- the request -------------------------------------------------------

    def _body(self, text: str) -> dict:
        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"Rule:\n{text}"},
            ],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }

    async def complete(self, text: str) -> str:
        """Ask the model to compile one rule.  Returns the raw message text."""
        body = self._body(text)
        if self.transport is not None:
            result = self.transport(body)
            if asyncio.iscoroutine(result):
                result = await result
            return result
        return await self._http_complete(body)

    async def _http_complete(self, body: dict) -> str:
        """Call the chat completions endpoint over plain HTTP."""
        import urllib.error
        import urllib.request

        if not self.api_key:
            raise CompileError("LLM_API_KEY is not set")
        if not self.model:
            raise CompileError("LLM_MODEL is not set")

        url = f"{self.base_url}/chat/completions"
        data = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._do_http, request, self.timeout_s)

    @staticmethod
    def _do_http(request, timeout_s: float) -> str:
        import urllib.error
        import urllib.request

        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise CompileError(f"LLM HTTP {exc.code}") from exc
        except Exception as exc:
            raise CompileError(f"LLM transport error: {exc!r}") from exc

        try:
            return payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise CompileError(f"unexpected LLM response shape: {exc!r}") from exc


def extract_json(text: str) -> Any:
    """Pull the JSON object out of a model reply.

    The model is asked for JSON only, but a reply may still be wrapped in a
    markdown fence or carry stray prose.  This finds the outermost JSON
    object.
    """
    if not isinstance(text, str):
        raise CompileError("the model did not return text")
    stripped = text.strip()
    if not stripped:
        raise CompileError("the model returned nothing")

    try:
        return json.loads(stripped)
    except ValueError:
        pass

    start = stripped.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(stripped)):
            char = stripped[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    candidate = stripped[start : index + 1]
                    try:
                        return json.loads(candidate)
                    except ValueError:
                        break
        start = stripped.find("{", start + 1)
    raise CompileError("the model reply contained no JSON object")


# --------------------------------------------------------------------------
# The compiler
# --------------------------------------------------------------------------


class RuleCompiler:
    """Compiles English rules to condition trees, with caching.

    * results are cached by the exact rule text;
    * simultaneous requests for the same text share one LLM call;
    * one ruleset's total compile time is capped, including one retry.
    """

    def __init__(self, client: Optional[LLMClient] = None, timeout_s: Optional[float] = None) -> None:
        self.client = client or _stub_client() or LLMClient()
        self.timeout_s = timeout_s if timeout_s is not None else COMPILE_TIMEOUT_S
        #: exact rule text -> compiled condition (or the error that stopped it)
        self._cache: dict[str, Any] = {}
        #: exact rule text -> the in-flight task shared by simultaneous callers
        self._inflight: dict[str, asyncio.Task] = {}

    # -- cache -------------------------------------------------------------

    def cache_get(self, text: str) -> Any:
        return self._cache.get(text)

    def cache_put(self, text: str, value: Any) -> None:
        self._cache[text] = value

    def clear_cache(self) -> None:
        self._cache.clear()

    # -- one rule ----------------------------------------------------------

    async def compile_text(self, text: str) -> dict:
        """Compile one rule text into a validated condition tree.

        Concurrent callers for the same text share a single LLM call.
        """
        cached = self._cache.get(text)
        if cached is not None:
            if isinstance(cached, CompileError):
                raise cached
            return cached

        task = self._inflight.get(text)
        if task is None:
            task = asyncio.ensure_future(self._compile_uncached(text))
            self._inflight[text] = task
            try:
                result = await task
            finally:
                self._inflight.pop(text, None)
        else:
            result = await asyncio.shield(task)

        if isinstance(result, CompileError):
            self._cache[text] = result
            raise result
        self._cache[text] = result
        return result

    async def _compile_uncached(self, text: str) -> Any:
        """Ask the model, with one retry, and validate the answer."""
        last_error: Optional[CompileError] = None
        for attempt in range(2):
            try:
                reply = await self.client.complete(text)
                payload = extract_json(reply)
                return validate_compiled(payload)
            except CompileError as exc:
                last_error = exc
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # transport or model nonsense
                last_error = CompileError(f"compile failed: {exc!r}")
        return last_error or CompileError("compile failed")

    # -- a whole ruleset ---------------------------------------------------

    async def compile_ruleset(self, ruleset: Any) -> tuple[Optional[list[dict]], Optional[str]]:
        """Compile every enabled rule of a ruleset, in parallel.

        Returns ``(compiled, None)`` on success, or ``(None, reason)`` when
        the ruleset could not be compiled within the time budget.

        The whole ruleset gets one shared time budget, so a ruleset with
        many slow rules fails as a whole rather than taking minutes.  The
        shape of the ruleset is checked first, before any LLM call.
        """
        try:
            enabled = validate_ruleset(ruleset)
        except CompileError as exc:
            return None, str(exc)
        if not enabled:
            return [], None
        try:
            compiled = await asyncio.wait_for(
                self._compile_all(enabled), timeout=self.timeout_s
            )
        except asyncio.TimeoutError:
            return None, "compile timed out"
        except CompileError as exc:
            return None, str(exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return None, f"compile error: {exc!r}"
        return compiled, None

    async def _compile_all(self, enabled: list[dict]) -> list[dict]:
        """Compile every enabled rule at once and collect the results."""
        results = await asyncio.gather(
            *(self.compile_text(rule["text"]) for rule in enabled),
            return_exceptions=True,
        )
        compiled = []
        for rule, result in zip(enabled, results):
            if isinstance(result, BaseException):
                raise result
            compiled.append(
                {
                    "id": rule["id"],
                    "priority": rule["priority"],
                    "text": rule["text"],
                    "when": result["when"],
                    "then": result["then"],
                    "stop": result["stop"],
                }
            )
        # Evaluation order: priority ascending, ties by id ascending.
        compiled.sort(key=lambda r: (r["priority"], r["id"]))
        return compiled


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------


def is_number(value: Any) -> bool:
    """True for a number.  ``bool`` is not a number."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def same_value(a: Any, b: Any) -> bool:
    """Strict equality: a number equals a number, anything else needs the
    same type.  ``True`` never equals ``1``."""
    if is_number(a) and is_number(b):
        return a == b
    return type(a) is type(b) and a == b


def leaf(fact_value: Any, op: str, want: Any) -> bool:
    """Evaluate one leaf condition.

    Every operator except ``is_missing`` is false when the fact is missing,
    null, or of the wrong type.  A surrounding ``not`` turns that into true.
    """
    if op == "is_missing":
        return fact_value is None
    if fact_value is None:
        return False

    same_type = (is_number(fact_value) and is_number(want)) or type(fact_value) is type(want)

    if op == "eq":
        return same_value(fact_value, want)
    if op == "neq":
        return same_type and not same_value(fact_value, want)
    if op in ("gt", "gte", "lt", "lte"):
        if not (is_number(fact_value) and is_number(want)):
            return False
        return {
            "gt": fact_value > want,
            "gte": fact_value >= want,
            "lt": fact_value < want,
            "lte": fact_value <= want,
        }[op]
    if op == "in":
        return any(same_value(fact_value, item) for item in want)
    if op == "not_in":
        return not any(same_value(fact_value, item) for item in want)
    if op == "contains_any":
        if not isinstance(fact_value, str):
            return False

        def norm(text: str) -> str:
            return unicodedata.normalize("NFC", text).lower()

        lowered = norm(fact_value)
        return any(norm(item) in lowered for item in want)
    raise CompileError(f"unknown operator {op!r}")


def holds(cond: dict, get_fact: Callable[[str], Any]) -> bool:
    """Evaluate a condition tree against a fact reader."""
    if "all" in cond:
        return all(holds(child, get_fact) for child in cond["all"])
    if "any" in cond:
        return any(holds(child, get_fact) for child in cond["any"])
    if "not" in cond:
        return not holds(cond["not"], get_fact)
    return leaf(get_fact(cond["fact"]), cond["op"], cond.get("value"))


@dataclass
class Evaluation:
    """The outcome of evaluating a ruleset against one event."""

    decision: str
    reason_codes: list[str]
    matched_rules: list[str]
    freeze: bool = False
    facts_read: set[str] = field(default_factory=set)


def evaluate(
    compiled: list[dict],
    get_fact: Callable[[str], Any],
    default: Optional[dict] = None,
) -> Evaluation:
    """Evaluate compiled rules against one event.

    The multi-match policy is :data:`MULTI_MATCH_POLICY`.

    ``default`` is the ruleset's own default.  When no rule matches, that
    default decides: its decision and its reason, with no matched rules.
    """
    matched: list[dict] = []
    facts_used: set[str] = set()

    for rule in compiled:
        if holds(rule["when"], get_fact):
            matched.append(rule)
            if rule["stop"]:
                break

    # The facts that go into the response are the ones read by ANY enabled
    # rule of the live ruleset, even by rules an earlier stop skipped.
    for rule in compiled:
        facts_used |= facts_read(rule["when"])

    if not matched:
        default = default or {}
        return Evaluation(
            decision=default.get("decision", "APPROVE"),
            reason_codes=[default.get("reason", "NONE")],
            matched_rules=[],
            facts_read=facts_used,
        )

    if MULTI_MATCH_POLICY == "first_match":
        winner = matched[0]
        decision = winner["then"]["decision"]
        reasons = [winner["then"]["reason"]]
    else:
        decision = max(
            (rule["then"]["decision"] for rule in matched), key=SEVERITY.get
        )
        reasons = list(
            dict.fromkeys(
                rule["then"]["reason"] for rule in matched if rule["then"]["reason"] != "NONE"
            )
        ) or ["NONE"]

    freeze = any(
        rule["then"]["decision"] == "DECLINE" and rule["then"]["freeze"] for rule in matched
    )

    return Evaluation(
        decision=decision,
        reason_codes=reasons,
        matched_rules=[rule["id"] for rule in matched],
        freeze=freeze,
        facts_read=facts_used,
    )
