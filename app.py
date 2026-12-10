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

import asyncio
import json
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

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


def _release_invalid_slot(event: dict) -> None:
    """An invalid event takes no seq's turn (section 2).

    Nothing is released and nothing moves forward: the seq slot stays open,
    exactly as if the event had never arrived.  A valid copy of that seq may
    still arrive later and be processed normally.  A later event that waits
    behind the open slot is released by the ordinary gap timeout.
    """
    return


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
        # The seq of an invalid event is never processed, so the slot must be
        # released: a later event may not block on it (section 3 ordering).
        _release_invalid_slot(event)
        return error_response(exc.code)

    session_id = event["session_id"]
    seq = event["seq"]

    session = registry.get(session_id)

    # ---- 2b. start compiling right away ------------------------------------
    # A valid SESSION_START or RULES_UPDATE starts compiling its ruleset
    # immediately, even if earlier seqs are still missing.  The result is
    # applied only when this event reaches its turn.
    if event["type"] in ("SESSION_START", "RULES_UPDATE"):
        session.begin_compile(event)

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
        # UNKNOWN_ACCOUNT is an invalid event: it takes no seq's turn.
        _release_invalid_slot(event)
        return error_response(exc.code)

    # ---- 5. ordering -------------------------------------------------------
    # This event has arrived.  Its slot is not a gap and is never given up.
    session.note_arrived(seq)

    # A seq the night already moved past can never be processed.
    if session.is_stale(seq):
        session.forget_arrived(seq)
        return error_response(STALE_SEQ)

    if seq < session.next_seq:
        # The slot was already given up (gap timeout) or the seq was skipped.
        session.forget_arrived(seq)
        return error_response(STALE_SEQ)

    # ---- 6. wait for our turn ---------------------------------------------
    # The gap timeout is measured from the moment the gap was first observed
    # on this session, so several requests waiting for the same missing seq
    # share one deadline.  When it expires the missing slot is given up
    # (never processed, not in history, no money effect) and we continue.
    #
    # A seq that has ARRIVED but is still compiling is not a gap: it must
    # never be given up.  The wait continues until the compile finishes.
    deadline = time.monotonic() + REQUEST_BUDGET_S - SAFETY_MARGIN_S
    while session.next_seq < seq:
        now = time.monotonic()
        gap_deadline = session.gap_deadline()
        if gap_deadline is not None and now >= gap_deadline:
            # Give up every missing slot up to (but not including) our seq
            # and continue processing in order.  The gap clock is NOT reset
            # here: one gap window covers the whole cascade.  A slot that
            # has arrived and is compiling is never given up.
            while session.next_seq < seq:
                if session.next_seq in session.compiling or session.next_seq in session.arrived:
                    break
                session.give_up_slot(session.next_seq)
            if session.next_seq >= seq:
                break
        if now >= deadline:
            return error_response(STALE_SEQ)
        await asyncio.sleep(min(0.002, max(0.0, deadline - now)))

    # ---- 7. process synchronously ----------------------------------------
    # The session state is shared between concurrently awaiting requests, so
    # re-check that our seq is still the one the session expects.  A
    # concurrent request may have moved the session on (that request would
    # then have produced the stored answer for this seq).
    if session.next_seq != seq:
        stored = session.responses.get(seq)
        if stored is not None:
            return JSONResponse(status_code=stored.status, content=stored.body)
        if session.is_stale(seq):
            return error_response(STALE_SEQ)

    # The ruleset of a SESSION_START or RULES_UPDATE was compiled ahead of
    # this turn; wait for it now.  A compile that failed or timed out means
    # 422 COMPILATION_FAILED.
    compiled = None
    if event["type"] in ("SESSION_START", "RULES_UPDATE"):
        compiled = await session.await_compile(seq)

    try:
        stored = session.process(event, compiled)
    except ValidationError as exc:
        return error_response(exc.code)
    return JSONResponse(status_code=stored.status, content=stored.body)
