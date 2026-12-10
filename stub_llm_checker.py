"""A test-only LLM stub that answers with the checker's exact rule meanings.

This is NOT part of the service.  It exists so the engine can be verified
against ``checker/oracle.py`` without a network LLM: every English rule the
checker plays is already translated by hand in ``checker/rules.py``, so this
stub replays those translations for the exact rule text.

The service never imports this module; it is selected with the
``LLM_STUB_MODULE`` environment variable, exactly like ``stub_llm``.

``c:\\ByteCity\\rules.py`` (the service) and ``c:\\ByteCity\\checker\\rules.py``
(the reference) share a module name.  The checker modules are therefore loaded
with the checker directory at the front of ``sys.path`` and with
``sys.modules["rules"]`` temporarily bound to the checker's own rules module,
so the checker's bare ``import rules`` / ``from rules import *`` resolve to the
reference copy and never to the service's.
"""

import importlib.util
import json
import os
import sys
import types
from pathlib import Path

CHECKER_DIR = Path(__file__).resolve().parent / "checker"

#: Seconds the stub waits before answering.
STUB_DELAY_S = float(os.environ.get("STUB_DELAY_S", "0"))

_EXACT: dict = {}
_LOADED = False


def _load_checker_module(name: str, filename: str) -> types.ModuleType:
    """Load one checker module under a private name, by file path."""
    private = f"_chk_{name}"
    existing = sys.modules.get(private)
    if existing is not None:
        return existing

    spec = importlib.util.spec_from_file_location(private, CHECKER_DIR / filename)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {filename} from {CHECKER_DIR}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[private] = module
    spec.loader.exec_module(module)
    return module


def _load_checker() -> types.ModuleType:
    """Load the checker's rules module, with the service's rules.py hidden.

    The checker's ``rules.py`` is loaded as ``_chk_rules`` and also bound to
    the bare name ``rules`` while the checker modules import it.
    """
    checker_rules = _load_checker_module("rules", "rules.py")

    saved_rules = sys.modules.get("rules")
    saved_path = list(sys.path)
    sys.modules["rules"] = checker_rules
    sys.path.insert(0, str(CHECKER_DIR))
    try:
        _load_checker_module("nights", "nights.py")
        check = _load_checker_module("check", "check.py")
    finally:
        sys.path[:] = saved_path
        if saved_rules is None:
            sys.modules.pop("rules", None)
        else:
            sys.modules["rules"] = saved_rules

    check.rules = checker_rules
    check.night0_events()
    return checker_rules


def _load() -> None:
    global _EXACT, _LOADED
    if _LOADED:
        return
    _EXACT = _load_checker().EXACT
    _LOADED = True


async def reply(text: str) -> str:
    """Answer with the checker's compiled rule for this rule text."""
    import asyncio

    if STUB_DELAY_S:
        await asyncio.sleep(STUB_DELAY_S)

    _load()
    rule = _EXACT.get(text)
    if rule is None:
        # An unknown text is a translation failure, not a JSON failure.
        raise KeyError(text)
    return json.dumps(rule)
