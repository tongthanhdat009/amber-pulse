import json
import re
from collections import deque
from contextlib import aclosing
from datetime import UTC, datetime
from threading import Lock
from time import monotonic
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from google.genai._interactions import APIError as InteractionError
from google.genai.errors import APIError
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from app.db.seed import chat_ready, config_row
from app.services.assistant import (
    Sources,
    answer,
    finalize_answer,
    generate_options,
    stream_text,
)
from app.services.gemini_store import get_client

router = APIRouter()
LINK_MARKERS = ("https://", "http://", "www.", "article url:", "[", "<")
LINK_START = re.compile("|".join(map(re.escape, LINK_MARKERS)), re.IGNORECASE)
LINK_PREFIXES = sorted(
    (marker[:size] for marker in LINK_MARKERS for size in range(1, len(marker))),
    key=len,
    reverse=True,
)


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    role: Literal["user", "model"]
    content: str = Field(min_length=1, max_length=2000)


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=1000)
    history: list[Turn] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def total(self):
        if len(self.message) + sum(len(t.content) for t in self.history) > 8000:
            raise ValueError("Request exceeds 8000 characters")
        return self


class Limits:
    def __init__(self):
        self.lock = Lock()
        self.day = None
        self.requests = {}
        self.count = 0

    def check(self, ip):
        with self.lock:
            day = datetime.now(UTC).date()
            timestamp = monotonic()
            if day != self.day:
                self.count = 0
                self.day = day
                self.requests = {
                    k: v for k, v in self.requests.items() if v[-1] > timestamp - 60
                }
            if self.count >= 200:
                raise HTTPException(429, "Daily chat limit reached.")
            calls = self.requests.setdefault(ip, deque())
            while calls and calls[0] <= timestamp - 60:
                calls.popleft()
            if len(calls) >= 20:
                raise HTTPException(429, "Try again in a minute.")
            self.count += 1
            calls.append(timestamp)


ERROR_MESSAGE = "Gemini could not answer. Try again later."
CHAT_ERRORS = (
    OSError,
    APIError,
    InteractionError,
    httpx.HTTPError,
    RuntimeError,
    ValueError,
    SQLAlchemyError,
)


def event(kind: str, data: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def chat_stream(state, config, turns):
    yield ": connected\n\n"
    sources = Sources()
    parts = []
    pending = ""
    link_seen = False

    def finish():
        with Session(state.engine) as session:
            return finalize_answer(session, config, "".join(parts), sources)

    try:
        with get_client(state.settings) as client:
            async with (
                client.aio as upstream,
                aclosing(stream_text(upstream, config, turns, sources)) as stream,
            ):
                async for text in stream:
                    parts.append(text)
                    # File Search annotations arrive after the text, sometimes after a split URL.
                    if link_seen:
                        continue
                    pending += text
                    marker = LINK_START.search(pending)
                    if marker:
                        link_seen = True
                        cut = marker.start()
                    else:
                        tail = pending.lower()
                        hold = next(
                            (len(p) for p in LINK_PREFIXES if tail.endswith(p)), 0
                        )
                        cut = len(pending) - hold
                    if cut:
                        yield event("delta", {"text": pending[:cut]})
                        pending = pending[cut:]
                # Interactions occasionally omits annotations even after a successful search.
                if sources.search_completed and not sources.references:
                    result = await upstream.models.generate_content(
                        **generate_options(config, turns)
                    )
                    parts = [sources.generated_text(result)]
        result = await run_in_threadpool(finish)
    except CHAT_ERRORS:
        yield event("error", {"detail": ERROR_MESSAGE})
        return
    yield event("done", result)


@router.post("/chat")
def chat(request: Request, question: Question):
    state = request.app.state
    with Session(state.engine) as session:
        config = config_row(session)
        if not chat_ready(session, state.settings, config):
            raise HTTPException(503, "Chat is waiting for the first Gemini sync.")
        ip = (
            request.headers.get("CF-Connecting-IP")
            if state.settings.app_env == "production"
            else None
        )
        state.limits.check(ip or request.client.host)
        history = [turn.model_dump() for turn in question.history]
        if "text/event-stream" in request.headers.get("accept", "").lower():
            turns = [*history, {"role": "user", "content": question.message}]
            return StreamingResponse(
                chat_stream(state, config, turns),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-store, no-transform",
                    "X-Accel-Buffering": "no",
                    "Vary": "Accept",
                },
            )
        try:
            with get_client(state.settings) as client:
                return answer(client, session, config, question.message, history)
        except CHAT_ERRORS:
            raise HTTPException(502, ERROR_MESSAGE) from None
