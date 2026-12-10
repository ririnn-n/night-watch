"""Night Watch HTTP service (SPEC.md sections 2 and 3).

Endpoints:
    GET  /health  -> 200 {"status":"ok"}
    POST /decide  -> one JSON response per event

The service is a single process: all session state lives in memory
(:mod:`session`).  The synchronous processing core lives in
``session.Session.process``; this module owns only the async waiting logic
(gap holds, gap timeouts) plus the HTTP plumbing.
"""

from __future__ import annotations

import json
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import rule_engine
from session import SessionRegistry
from validation import (
    HTTP_STATUS,
    MALFORMED_JSON,
    STALE_SEQ,
    UNKNOWN_SESSION,
    ValidationError,
    validate_event,
)

app = FastAPI(title="Night Watch")

registry = SessionRegistry()

#: Hard ceiling for a single /decide request (SPEC: 8 s per /decide).
REQUEST_BUDGET_S = 8.0

#: Safety margin so we always answer before the 8 s client deadline.
SAFETY_MARGIN_S = 0.25


def error_response(code: str) -> JSONResponse:
    status = HTTP_STATUS.get(code, 400)
    return JSONResponse(status_code=status, content={"error": code})


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    # ---- 1. parse the body ------------------------------------------------
    raw = await request.body()
    try:
        event = json.loads(raw)
    except Exception:
        return error_response(MALFORMED_JSON)
    if not isinstance(event, dict):
        return error_response(MALFORMED_JSON)

    # ---- 2. validate on arrival, before any buffering ---------------------
    # An invalid event changes no state, is not stored, does not take its
    # seq's turn and must never enter the ordering buffer.
    try:
        validate_event(event)
    except ValidationError as exc:
        # The slot stays open: a valid event with this seq may still arrive.
        # If it never does, the normal gap timeout gives the slot up.
        return error_response(exc.code)

    session_id = event["session_id"]
    seq = event["seq"]

    session = registry.get(session_id)

    # ---- 3. duplicate / mismatch -----------------------------------------
    try:
        stored = session.duplicate_response(event)
    except ValidationError as exc:
        return error_response(exc.code)
    if stored is not None:
        # Exactly the stored first response (status + body).
        return JSONResponse(status_code=stored.status, content=stored.body)

    # ---- 4. session / account checks -------------------------------------
    # SESSION_START creates the night, so it is exempt from UNKNOWN_SESSION.
    # Every other event requires a SESSION_START to have been seen first.
    if event["type"] != "SESSION_START" and not session.started:
        return error_response(UNKNOWN_SESSION)
    try:
        session.check_known_account(event)
    except ValidationError as exc:
        # UNKNOWN_ACCOUNT is an invalid event: its slot stays open, as above.
        return error_response(exc.code)

    # ---- 5. ordering -------------------------------------------------------
    # A seq the night already moved past can never be processed.
    if session.is_stale(seq):
        return error_response(STALE_SEQ)

    if seq < session.next_seq:
        # The slot was already given up (gap timeout) or the seq was skipped.
        return error_response(STALE_SEQ)

    # ---- 6. wait for our turn ---------------------------------------------
    # The gap timeout is measured from the moment the gap was first observed
    # on this session, so several requests waiting for the same missing seq
    # share one deadline.  When it expires the missing slot is given up
    # (never processed, not in history, no money effect) and we continue.
    session.arrived.add(seq)
    # Read new rules now, before our turn, so later events wait as little as possible.
    if event["type"] in ("SESSION_START", "RULES_UPDATE"):
        ruleset = event["rules"] if event["type"] == "RULES_UPDATE" else event["config"]["rules"]
        try:
            await rule_engine.prepare(ruleset)
        except (KeyError, TypeError):
            pass    # a malformed ruleset is answered with 422 when its turn comes
    deadline = time.monotonic() + REQUEST_BUDGET_S - SAFETY_MARGIN_S
    while session.next_seq < seq:
        now = time.monotonic()
        if now >= deadline:
            return error_response(STALE_SEQ)
        wake_at = deadline
        # Only a seq that never arrived is a gap.  One that arrived is waiting
        # in its own request and will process itself, however long it takes.
        if session.next_seq not in session.arrived:
            gap_deadline = session.gap_deadline()
            if now >= gap_deadline:
                # Give up the slots that never arrived, and stop at the first
                # one that did.
                while session.next_seq < seq and session.next_seq not in session.arrived:
                    session.give_up_slot(session.next_seq)
                session.notify()
                continue
            wake_at = min(deadline, gap_deadline)
        await session.wait_for_change(wake_at - now)

    # ---- 7. process synchronously ----------------------------------------
    # The session state is shared between concurrently awaiting requests, so
    # re-check that our seq is still the one the session expects.  A
    # concurrent request may have moved the session on (that request would
    # then have produced the stored answer for this seq).
    if session.next_seq != seq:
        # A copy that waited next to the original still needs the payload check.
        try:
            stored = session.duplicate_response(event)
        except ValidationError as exc:
            return error_response(exc.code)
        if stored is not None:
            return JSONResponse(status_code=stored.status, content=stored.body)
        if session.is_stale(seq):
            return error_response(STALE_SEQ)

    try:
        stored = session.process(event)
    except ValidationError as exc:
        return error_response(exc.code)
    return JSONResponse(status_code=stored.status, content=stored.body)
