"""Ask every question in questions.md on each model, and save the answers to grade.

    .venv/bin/python tests/run_questions.py

It asks for an Anthropic API key, keeps it in memory only, and spends real credits: up to $3 in all.
It runs the same code as the live chat but skips its table, so the public limits don't change.
Run it again to pick up where it stopped. Answers go to tests/results/.
"""

import asyncio
import getpass
import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import anthropic  # noqa: E402
import httpx2  # noqa: E402

import chat  # noqa: E402
from app import explain  # noqa: E402
from config import PRICES, Settings  # noqa: E402
from data import DataServer  # noqa: E402
from store import Turn  # noqa: E402

RESULTS = HERE / "results"
MOST_MICROS = 3_000_000
# Room for one question in progress on each model, at the most it could cost.
HEADROOM = sum(int(price.output * 20_000) for price in PRICES.values())
QUESTION = re.compile(r"^\*\*(\d+)\. (?:Follow-up to (\d+): )?(.+?)\*\*", re.MULTILINE)


def read_questions():
    found = QUESTION.findall((HERE / "questions.md").read_text(encoding="utf-8"))
    return [(int(number), int(after) if after else None, question) for number, after, question in found]


def spent():
    return sum(answer["micros"] for path in RESULTS.glob("*.json")
               for answer in json.loads(path.read_text(encoding="utf-8")).values())


async def run_model(model, client, http, questions):
    settings = Settings(model=model)
    path = RESULTS / f"{model}.json"
    answers = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for number, after, question in questions:
        if str(number) in answers:
            continue
        if spent() > MOST_MICROS - HEADROOM:
            print(f"{model}: stopped before question {number} to stay under ${MOST_MICROS / 1e6:.0f}", flush=True)
            return
        turns = []
        if after:
            first = answers[str(after)]
            turns = [Turn(first["question"], first["answer"], first["sql"], first["pictures"])]
        outcome, events, error = chat.Outcome(), [], None
        started = time.monotonic()
        try:
            async with asyncio.timeout(settings.question_seconds):
                await chat.answer(client, DataServer(http, settings), settings, turns, question, outcome, events.append)
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
            raise
        except Exception as exc:
            error = {**explain(exc), "detail": f"{type(exc).__name__}: {exc}"[:500]}
        seconds = round(time.monotonic() - started, 1)
        answers[str(number)] = {
            "question": question, "answer": outcome.answer, "sql": outcome.sql, "pictures": outcome.pictures,
            "error": error, "seconds": seconds, "data_calls": outcome.data_calls,
            "micros": outcome.micros + (settings.reserve_micros if outcome.call_open else 0)}
        path.write_text(json.dumps(answers, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"{model}: {number} of {len(questions)}, {seconds}s, "
              f"${answers[str(number)]['micros'] / 1e6:.3f}{', ' + error['code'] if error else ''}", flush=True)


async def main(client):
    RESULTS.mkdir(exist_ok=True)
    async with httpx2.AsyncClient() as http:
        await asyncio.gather(*(run_model(model, client, http, read_questions()) for model in PRICES))
    print(f"Finished. Total so far: ${spent() / 1e6:.2f}")


if __name__ == "__main__":
    key = getpass.getpass("Anthropic API key (hidden as you paste): ").strip()
    try:
        asyncio.run(main(anthropic.AsyncAnthropic(api_key=key, timeout=60)))
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
        sys.exit(f"Anthropic refused that key: {exc.message}")
