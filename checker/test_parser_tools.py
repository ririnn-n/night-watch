"""Compares two rules by meaning."""
import oracle


def norm(c):
    """Same meaning, same shape: undefined facts are all alike, nested all/any are flattened."""
    for k in ("all", "any"):
        if k in c:
            out = []
            for x in map(norm, c[k]): out += x[k] if k in x and x[k] else [x]
            return out[0] if len(out) == 1 else {k: sorted(out, key=repr)}
    if "not" in c: return {"not": norm(c["not"])}
    f = c["fact"]
    if not f.startswith("event.") and not oracle.graded_fact(f): f = "UNDEFINED"
    return {"fact": f, "op": c["op"], "value": None if c["op"] == "is_missing" else repr(c.get("value"))}


def meaning(r):
    return norm(r["when"]), r["then"]["decision"], r["then"]["reason"], bool(r["then"].get("freeze")), r["stop"]
