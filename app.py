"""The chat's web endpoint: POST /ask with a question, and get the answer back as it is written.

The reply is one JSON object per line. Each has a type:

    status        what is happening now, to show while waiting
    text          the next piece of the answer
    reset         discard the text so far; it was a note, not the answer
    query         SQL that ran, with its first rows
    drawing       a picture Claude drew: an SVG document, its title, and a description. It replaces an earlier one
    platform_diagram  show the site's own architecture diagram
    done          the answer is complete and saved
    error         something went wrong, with a message for the visitor

A question that is turned away before it starts gets a plain JSON error and a 4xx or 5xx status.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from zoneinfo import ZoneInfo

import anthropic
import anyio
import boto3
import httpx2
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

import chat
from config import Settings
from data import DataServer, DataUnavailable
from store import DailyLimit, Store, Turn, VisitorLimit, next_reset, zone_for

log = logging.getLogger("data542-chat")
MAX_BODY = 8 * 1024
CONVERSATION = re.compile(r"[0-9a-f]{32}")
BUDGET_WORDS = ("usage limits", "credit balance")


class TurnedAway(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.status = status
        self.body = {"code": code, "message": message, **extra}


def count(metric: str) -> None:
    """Record a CloudWatch metric by writing a log line in its embedded metric format."""
    print(json.dumps({
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {"Namespace": "data542-chat", "Dimensions": [[]], "Metrics": [{"Name": metric, "Unit": "Count"}]}],
        },
        metric: 1,
    }), flush=True)


def explain(exc: Exception) -> dict[str, Any]:
    """Turn a failure into a message for the visitor."""
    if isinstance(exc, chat.CannotAnswer):
        return {"code": exc.code, "message": str(exc)}
    count("Failures")
    if isinstance(exc, DataUnavailable):
        log.error("Data server: %s", exc)
        return {"code": "data_unavailable", "message": "The data can't be reached right now. Please try again later."}
    if isinstance(exc, anthropic.APIStatusError):
        log.error("Claude API %s, request %s: %s", exc.status_code, exc.request_id, exc.message)
        if any(words in exc.message.lower() for words in BUDGET_WORDS):
            return {"code": "budget", "message": "The chat has used up its budget for now. Please come back later."}
        if exc.status_code == 429 or exc.status_code >= 500:
            return {"code": "busy", "message": "Claude is busy right now. Please try again in a few minutes."}
    elif isinstance(exc, TimeoutError):
        log.error("The question ran out of time")
        return {"code": "timeout", "message": "That took too long. Try a narrower question."}
    elif isinstance(exc, anthropic.APIConnectionError):
        log.error("Claude API connection: %r", exc)
        return {"code": "busy", "message": "Claude can't be reached right now. Please try again in a few minutes."}
    else:
        log.error("Unexpected failure", exc_info=exc)
    return {"code": "failed", "message": "Something went wrong on our side. Please try again later."}


def visitor_ip(request: Request, settings: Settings) -> str:
    if settings.in_lambda:
        # The Web Adapter sets this header from the Lambda event, so a visitor can't fake it.
        return json.loads(request.headers["x-amzn-request-context"])["http"]["sourceIp"]
    return request.client.host


async def read_question(request: Request, settings: Settings) -> tuple[str, str | None, ZoneInfo]:
    if request.headers.get("origin") not in settings.origins:
        raise TurnedAway(403, "wrong_site", "This chat only works on data542.com.")
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise TurnedAway(415, "bad_request", "Send the question as JSON.")
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise TurnedAway(413, "bad_request", "That request is too large.")
    try:
        body = json.loads(raw)
        question, conversation = body["question"].strip(), body.get("conversation_id")
        zone = zone_for(body.get("timezone"))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise TurnedAway(400, "bad_request", "Send a question.") from None
    if not question:
        raise TurnedAway(400, "bad_request", "Type a question first.")
    if len(question) > settings.question_chars:
        raise TurnedAway(400, "question_too_long", f"Questions can be up to {settings.question_chars} characters.")
    if conversation is not None and not (isinstance(conversation, str) and CONVERSATION.fullmatch(conversation)):
        raise TurnedAway(400, "bad_request", "That conversation ID isn't valid.")
    return question, conversation, zone


class Chat:
    """Holds the clients and answers requests."""

    def __init__(self, settings: Settings, store: Store, http: httpx2.AsyncClient,
                 claude: anthropic.AsyncAnthropic | None = None):
        self.settings = settings
        self.store = store
        self.data = DataServer(http, settings)
        self._claude = claude

    async def claude(self) -> anthropic.AsyncAnthropic:
        if self._claude is None:
            options: dict[str, Any] = {"timeout": 60.0}
            if self.settings.key_parameter:
                options["api_key"] = await asyncio.to_thread(self._read_key)
            self._claude = anthropic.AsyncAnthropic(**options)
        return self._claude

    def _read_key(self) -> str:
        found = boto3.client("ssm").get_parameter(Name=self.settings.key_parameter, WithDecryption=True)
        return found["Parameter"]["Value"].strip()

    async def ask(self, request: Request) -> Response:
        try:
            if not self.settings.enabled:
                raise TurnedAway(503, "off", "The chat is turned off right now.")
            question, conversation, zone = await read_question(request, self.settings)
            turns, day, left = await self._admit(visitor_ip(request, self.settings), conversation, zone)
        except TurnedAway as exc:
            return JSONResponse(exc.body, status_code=exc.status)
        except Exception as exc:
            return JSONResponse(explain(exc), status_code=500)
        return StreamingResponse(
            self._stream(question, conversation or secrets.token_hex(16), turns, day, left),
            media_type="application/x-ndjson", headers={"cache-control": "no-store"})

    async def _admit(self, ip: str, conversation: str | None, zone: ZoneInfo) -> tuple[list[Turn], str, int]:
        """Check every limit. The money is set aside last, so nothing after it can turn a question away."""
        settings = self.settings
        turns: list[Turn] = []
        if conversation:
            turns = await asyncio.to_thread(self.store.load, conversation)
            if not turns:
                raise TurnedAway(404, "conversation_gone", "That conversation has expired. Please start a new one.")
            if len(turns) >= settings.conversation_questions:
                raise TurnedAway(409, "conversation_full",
                                 f"A conversation can have {settings.conversation_questions} questions. "
                                 "Please start a new one.")
        try:
            left = await asyncio.to_thread(self.store.count_question, ip, zone)
            day = await asyncio.to_thread(self.store.reserve)
        except VisitorLimit:
            raise TurnedAway(429, "visitor_limit",
                             f"You've asked {settings.visitor_questions} questions today, which is the limit.",
                             resets_at=next_reset(zone).isoformat()) from None
        except DailyLimit:
            raise TurnedAway(429, "daily_limit", "The chat has reached its spending limit for today.",
                             resets_at=next_reset().isoformat()) from None
        return turns, day, left

    async def _stream(self, question: str, conversation: str, turns: list[Turn], day: str,
                      left: int) -> AsyncIterator[str]:
        """Send events as they happen. The work runs in its own task so a deadline can stop it cleanly."""
        events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        work = asyncio.create_task(self._work(question, conversation, turns, day, left, events.put_nowait))
        work.add_done_callback(lambda _: events.put_nowait(None))
        try:
            while (event := await events.get()) is not None:
                yield json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n"
        finally:
            # If the visitor left, stop paying for the answer, but still record what it cost.
            work.cancel()
            with anyio.CancelScope(shield=True):
                await asyncio.wait([work])

    async def _work(self, question: str, conversation: str, turns: list[Turn], day: str, left: int,
                    emit: chat.Emit) -> None:
        outcome = chat.Outcome()
        started = time.monotonic()
        ending = "stopped"
        try:
            async with asyncio.timeout(self.settings.question_seconds):
                await chat.answer(await self.claude(), self.data, self.settings, turns, question, outcome, emit)
            turn = Turn(question, outcome.answer, outcome.sql, outcome.pictures)
            await asyncio.to_thread(self.store.save, conversation, len(turns) + 1, turn, outcome.micros)
            ending = "answered"
            emit({"type": "done", "conversation_id": conversation, "questions_left_today": left,
                  "questions_left_here": self.settings.conversation_questions - len(turns) - 1})
        except Exception as exc:
            problem = explain(exc)
            ending = problem["code"]
            emit({"type": "error", **problem})
        finally:
            await self._settle(day, outcome)
            log.info("%s in %.1fs, %d data calls, $%.4f, %s", ending, time.monotonic() - started,
                     outcome.data_calls, outcome.micros / 1e6, self.settings.model)

    async def _settle(self, day: str, outcome: chat.Outcome) -> None:
        # A call that was cut off has an unknown cost, so charge the full reservation on top.
        micros = outcome.micros + (self.settings.reserve_micros if outcome.call_open else 0)
        try:
            full = await asyncio.to_thread(self.store.settle, day, micros)
            if full and await asyncio.to_thread(self.store.first_alert, day):
                count("DailyLimitReached")
            if await asyncio.to_thread(self.store.busy_week, day):
                count("BusyWeek")
        except Exception:
            count("Failures")
            log.exception("Could not record the cost of a question")


def create_app(chat_app: Chat | None = None) -> Starlette:
    logging.basicConfig(format="%(levelname)s %(message)s")
    log.setLevel(logging.INFO)
    owned = None
    if chat_app is None:
        settings = Settings.from_env()
        owned = httpx2.AsyncClient()
        chat_app = Chat(settings, Store(boto3.resource("dynamodb").Table(settings.table), settings), owned)

    @asynccontextmanager
    async def lifespan(_):
        yield
        if owned:
            await owned.aclose()

    return Starlette(routes=[Route("/ask", chat_app.ask, methods=["POST"])], lifespan=lifespan)
