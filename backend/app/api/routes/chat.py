import asyncio
import json
import logging
import secrets
from collections import deque
from contextlib import aclosing
from datetime import UTC, datetime
from threading import Lock
from time import monotonic
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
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
    classification_options,
    finalize_answer,
    generate_options,
    stream_text,
)
from app.services.gemini_store import get_client

router = APIRouter()
logger = logging.getLogger(__name__)
CHAT_TIMEOUT = 30
CLIENT_COOKIE = "__Host-optibot"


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


def report_failure(exc):
    code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    logger.warning(
        "Chat failed: %s status=%s",
        type(exc).__name__,
        code if isinstance(code, int) else "-",
    )


async def chat_stream(state, config, turns, key):
    sources = Sources()
    parts = []

    def finish(content, verdict):
        with Session(state.engine) as session:
            return finalize_answer(session, config, content, sources, verdict)

    try:
        with get_client(state.settings, state.chat_quota) as client:
            async with (
                asyncio.timeout(CHAT_TIMEOUT),
                client.aio as upstream,
                aclosing(stream_text(upstream, config, turns, sources)) as stream,
            ):
                async for text in stream:
                    if not parts:
                        yield event("status", {"phase": "verifying"})
                    parts.append(text)
                # Interactions occasionally omits annotations even after a successful search.
                if sources.needs_grounding:
                    result = await upstream.models.generate_content(
                        **generate_options(config, turns)
                    )
                    content = sources.generated_text(result)
                else:
                    content = "".join(parts)
                options = classification_options(config, content, sources)
                verdict = (
                    await upstream.models.generate_content(**options)
                    if options
                    else None
                )
        result = await run_in_threadpool(finish, content, verdict)
    except CHAT_ERRORS as exc:
        report_failure(exc)
        yield event("error", {"detail": ERROR_MESSAGE})
        return
    state.chat_cache.put(key, result)
    for frame in answer_events(result):
        yield frame


def answer_events(result):
    if result["citations"]:
        yield event("status", {"phase": "verified"})
        body = result["content_markdown"].partition("\n\nArticle URL: ")[0]
        for line in body.splitlines(keepends=True):
            yield event("delta", {"text": line})
    yield event("done", result)


async def stream_response(state, config, turns, key, cached):
    yield ": connected\n\n"
    if cached is not None:
        for frame in answer_events(cached):
            yield frame
        return
    async with aclosing(chat_stream(state, config, turns, key)) as stream:
        async for frame in stream:
            yield frame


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
        turns = [*history, {"role": "user", "content": question.message}]
        cookie = request.cookies.get(CLIENT_COOKIE)
        client_id = cookie or secrets.token_urlsafe(32)
        key = state.chat_cache.key(session, config, turns, client_id)
        cached = state.chat_cache.get(key)
        if "text/event-stream" in request.headers.get("accept", "").lower():
            response = StreamingResponse(
                stream_response(state, config, turns, key, cached),
                media_type="text/event-stream",
                headers={"X-Accel-Buffering": "no"},
            )
        elif cached is not None:
            response = JSONResponse(cached)
        else:
            try:
                with get_client(state.settings, state.chat_quota) as client:
                    result = answer(client, session, config, question.message, history)
            except CHAT_ERRORS as exc:
                report_failure(exc)
                raise HTTPException(502, ERROR_MESSAGE) from None
            state.chat_cache.put(key, result)
            response = JSONResponse(result)
    response.headers["Cache-Control"] = "no-store, no-transform"
    response.headers["Vary"] = "Accept"
    response.headers["X-Chat-Cache"] = "hit" if cached is not None else "miss"
    if not cookie:
        response.set_cookie(
            CLIENT_COOKIE, client_id, secure=True, httponly=True, samesite="strict"
        )
    return response
