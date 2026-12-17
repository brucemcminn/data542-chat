"""Answer one question: ask Claude, run the data calls it makes, and stream the answer."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import anthropic

import data as data_tools
import drawing
from config import Settings
from data import DataServer
from store import Turn

PROMPT = (Path(__file__).resolve().parent / "prompt.md").read_text(encoding="utf-8")
TOOLS = data_tools.TOOLS + drawing.TOOLS
STATUS = {
    "list_datasets": "Finding the right data",
    "get_data_definitions": "Reading the data definitions",
    "query": "Looking up the data",
    "describe_pipeline": "Reading how the pipeline works",
    "show_platform_diagram": "Getting the diagram",
    "draw": "Drawing",
}
LAST_CALL = (
    "No more tool calls are available for this question. Answer now from what you have already found. "
    "If that isn't enough, say what you couldn't check. Don't guess."
)

Emit = Callable[[dict[str, Any]], None]


class CannotAnswer(Exception):
    """Claude stopped without a usable answer. The message is for the visitor."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Outcome:
    """Filled in as the question runs, so the cost is known even if it stops partway."""

    answer: str = ""
    sql: list[str] = field(default_factory=list)
    pictures: list[dict[str, Any]] = field(default_factory=list)
    micros: int = 0
    data_calls: int = 0
    # True while a Claude call is running, when its cost is not known yet.
    call_open: bool = False


def history(turns: list[Turn]) -> list[dict[str, Any]]:
    """Earlier questions as Claude sees them: the question, the SQL that ran, the pictures, and the answer."""
    messages = []
    latest = max((i for i, turn in enumerate(turns) if turn.pictures), default=None)
    for i, turn in enumerate(turns):
        content = turn.question
        if turn.sql:
            content += "\n\n<sql_already_run>\n" + "\n\n".join(turn.sql) + "\n</sql_already_run>"
        for picture in turn.pictures:
            # Only the latest drawing is sent whole, so it can be changed without paying for all of them.
            svg = picture.get("svg", "") if i == latest else ""
            content += f"\n\n<picture_already_shown>\n{picture.get('title', 'The platform diagram')}\n{svg}\n" \
                       "</picture_already_shown>"
        messages += [{"role": "user", "content": content}, {"role": "assistant", "content": turn.answer}]
    return messages


async def answer(
    claude: anthropic.AsyncAnthropic, data: DataServer, settings: Settings,
    turns: list[Turn], question: str, outcome: Outcome, emit: Emit,
) -> None:
    started = time.monotonic()
    date = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%A, %B %-d, %Y")
    messages = [
        *history(turns),
        {"role": "user", "content": question},
        {"role": "system", "content": f"Today is {date}, Pacific time."},
    ]
    emit({"type": "status", "text": "Thinking"})

    while True:
        last = (
            outcome.data_calls >= settings.data_calls
            or outcome.micros >= settings.question_micros
            or time.monotonic() - started >= settings.data_seconds
        )
        if last:
            messages.append({"role": "system", "content": LAST_CALL})

        outcome.call_open = True
        streaming = False
        try:
            async with claude.messages.stream(
                model=settings.model,
                max_tokens=settings.max_tokens,
                output_config={"effort": settings.effort},
                # The first marker caches the tools and instructions for every visitor. The
                # second caches this question's growing conversation between data calls.
                system=[{"type": "text", "text": PROMPT, "cache_control": {"type": "ephemeral"}}],
                cache_control={"type": "ephemeral"},
                tools=TOOLS,
                tool_choice={"type": "none"} if last else {"type": "auto", "disable_parallel_tool_use": True},
                messages=messages,
            ) as stream:
                streaming = True
                async for event in stream:
                    if event.type == "text":
                        emit({"type": "text", "text": event.text})
                    elif event.type == "content_block_start" and event.content_block.type == "tool_use":
                        # Sent before the call is written, because a drawing takes a while to write.
                        emit({"type": "status", "text": STATUS.get(event.content_block.name, "Working")})
                message = await stream.get_final_message()
        except anthropic.APIStatusError:
            if not streaming:
                outcome.call_open = False  # Claude refused the request outright, so it cost nothing.
            raise
        outcome.micros += settings.price.micros(message.usage)
        outcome.call_open = False

        text = "".join(block.text for block in message.content if block.type == "text").strip()
        if message.stop_reason == "refusal":
            raise CannotAnswer("declined", "I can't help with that one. Try a question about the weather, "
                                           "swing trading, or currency data.")
        if message.stop_reason == "max_tokens":
            raise CannotAnswer("too_long", "That answer ran too long to finish. Try a narrower question.")
        if message.stop_reason != "tool_use":
            if not text:
                raise CannotAnswer("no_answer", "I couldn't come up with an answer. Try asking another way.")
            outcome.answer = text
            return

        if text:
            emit({"type": "reset"})  # That was a note before a data call, not the answer.
        messages.append({"role": "assistant", "content": message.content})
        results = []
        for block in message.content:
            if block.type == "tool_use":
                results.append(await _run(data, settings, block, outcome, emit))
        messages.append({"role": "user", "content": results})


async def _run(data: DataServer, settings: Settings, block, outcome: Outcome, emit: Emit) -> dict[str, Any]:
    reply = {"type": "tool_result", "tool_use_id": block.id}
    if outcome.data_calls >= settings.data_calls:
        return {**reply, "content": "No tool calls are left for this question.", "is_error": True}
    outcome.data_calls += 1
    if block.name in drawing.NAMES:
        result, picture = drawing.run(block.name, block.input)
        if picture:
            # One of each kind for an answer, so a corrected drawing replaces the first one.
            outcome.pictures = [p for p in outcome.pictures if p["type"] != picture["type"]] + [picture]
            emit(picture)
    else:
        result = await data.call(block.name, block.input)
    if result.table:
        outcome.sql.append(result.table["sql"])
        emit({"type": "query", **result.table})
    emit({"type": "status", "text": "Thinking"})
    return {**reply, "content": result.text, "is_error": result.is_error}
