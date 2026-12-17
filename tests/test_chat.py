"""Answering questions: the Claude loop, the data calls, and what reaches the page."""

import asyncio
import json

import httpx2
import pytest

from config import PRICES, Settings
from fakes import claude_error, rows, text, tool

SQL = "SELECT day, high FROM weather_5min"


def kinds(events):
    return [e["type"] for e in events]


def written(events):
    """The answer as the page would show it."""
    answer = ""
    for event in events:
        answer = "" if event["type"] == "reset" else answer + event.get("text", "") * (event["type"] == "text")
    return answer


def test_answer_with_a_query(site):
    s = site(tool("get_data_definitions", dataset="weather_5min"), tool("query", sql=SQL), text("It was 90 F."))
    events = s.ask()
    assert written(events) == "It was 90 F."
    assert [e for e in events if e["type"] == "query"] == [
        {"type": "query", "sql": SQL, "columns": ["day", "high"], "rows": [[0, 0.0], [1, 1.5]], "truncated": False}]
    done = events[-1]
    assert done["type"] == "done" and done["questions_left_today"] == 9 and done["questions_left_here"] == 9
    assert [c["name"] for c in s.data.calls] == ["get_data_definitions", "query"]


def test_claude_gets_its_own_blocks_back_unchanged(site):
    s = site(tool("query", sql=SQL), text("Done."))
    s.ask()
    first, second = s.claude.requests
    assert first["messages"][0] == {"role": "user", "content": "How hot was it?"}
    assert first["messages"][1]["role"] == "system" and "Today is" in first["messages"][1]["content"]
    assert second["messages"][:2] == first["messages"]
    assert [b["type"] for b in second["messages"][2]["content"]] == ["thinking", "tool_use"]
    assert second["messages"][2]["content"][0]["signature"] == "sig-1"
    assert second["messages"][3]["content"][0]["tool_use_id"] == "toolu_query"
    assert first["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}


def test_a_note_before_a_data_call_is_not_part_of_the_answer(site):
    s = site(tool("query", _note="Let me look.", sql=SQL), text("It was 90 F."))
    assert written(s.ask()) == "It was 90 F."
    assert s.items("conversation#")[0]["answer"] == "It was 90 F."


def test_six_data_calls_then_it_must_answer(site):
    s = site(*[tool("query", sql=SQL)] * 6, text("That's all I found."))
    assert written(s.ask()) == "That's all I found."
    assert len(s.data.calls) == 6 and len(s.claude.requests) == 7
    assert s.claude.requests[5]["tool_choice"]["type"] == "auto"
    final = s.claude.requests[6]
    assert final["tool_choice"] == {"type": "none"}
    assert final["messages"][-1]["role"] == "system" and "No more tool calls" in final["messages"][-1]["content"]


def test_an_expensive_question_must_finish(site):
    # 15,000 output tokens on Opus 5.5 is $0.30, over the $0.20 cap.
    s = site(tool("query", sql=SQL, output_tokens=15_000), text("Here it is."))
    s.ask()
    assert s.claude.requests[1]["tool_choice"] == {"type": "none"}


def test_no_new_data_calls_late_in_a_question(site):
    s = site(text("Quick answer."), data_seconds=0)
    s.ask()
    assert s.claude.requests[0]["tool_choice"] == {"type": "none"}


def test_claude_sees_100_rows_and_the_page_20(site):
    s = site(tool("query", sql=SQL), text("Done."))
    s.data.result = rows(500, truncated=True)
    events = s.ask()
    seen = json.loads(s.claude.requests[1]["messages"][3]["content"][0]["content"])
    assert len(seen["rows"]) == 100 and seen["truncated"] is True
    shown = next(e for e in events if e["type"] == "query")
    assert len(shown["rows"]) == 20 and shown["truncated"] is True


def test_wide_rows_are_cut_to_size(site):
    s = site(tool("query", sql=SQL), text("Done."))
    s.data.result = {"columns": ["x"], "rows": [["y" * 1_000]] * 100, "row_count": 100, "truncated": False}
    s.ask()
    content = s.claude.requests[1]["messages"][3]["content"][0]["content"]
    assert len(content) <= 20_000 and json.loads(content)["truncated"] is True


def test_one_huge_value_never_reaches_claude(site):
    s = site(tool("query", sql=SQL), text("Done."))
    s.data.result = {"columns": ["x"], "rows": [["y" * 900_000]], "row_count": 1, "truncated": False}
    events = s.ask()
    result = s.claude.requests[1]["messages"][3]["content"][0]
    assert result["is_error"] is True and len(result["content"]) < 200
    assert "query" not in kinds(events)


def test_a_failed_query_goes_back_to_claude_and_stays_off_the_page(site):
    s = site(tool("query", sql="SELECT nope"), text("I couldn't find that."))
    s.data.result = "Binder Error: nope"
    events = s.ask()
    result = s.claude.requests[1]["messages"][3]["content"][0]
    assert result["is_error"] is True and "Binder Error" in result["content"]
    assert "query" not in kinds(events) and events[-1]["type"] == "done"


def test_follow_up_carries_the_question_sql_and_answer(site):
    s = site(tool("query", sql=SQL), text("It was 90 F."), text("It was 88 F."))
    conversation = s.ask("How hot was 2025?")[-1]["conversation_id"]
    done = s.ask("And 2024?", conversation=conversation)[-1]
    assert done["conversation_id"] == conversation and done["questions_left_here"] == 8
    messages = s.claude.requests[-1]["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "system"]
    assert messages[0]["content"].startswith("How hot was 2025?") and SQL in messages[0]["content"]
    assert messages[1]["content"] == "It was 90 F." and messages[2]["content"] == "And 2024?"


@pytest.mark.parametrize("reply, code", [
    (text("", stop="refusal"), "declined"),
    (text("Half an ans", stop="max_tokens"), "too_long"),
    (text(""), "no_answer"),
    (claude_error(529, "Overloaded"), "busy"),
    (claude_error(400, "You have reached your specified workspace API usage limits."), "budget"),
    (claude_error(400, "Your credit balance is too low to access the Anthropic API."), "budget"),
    (claude_error(401, "invalid x-api-key"), "failed"),
])
def test_claude_problems_become_clear_messages(site, reply, code):
    s = site(reply)
    last = s.ask()[-1]
    assert last["type"] == "error" and last["code"] == code and last["message"]
    assert "api-key" not in last["message"]
    assert s.items("conversation#") == []


def test_data_server_down(site, capsys):
    s = site(tool("query", sql=SQL), text("unused"))
    s.data.result = httpx2.Response(429)
    last = s.ask()[-1]
    assert last["code"] == "data_unavailable"
    assert len(s.claude.requests) == 1
    assert '"Failures": 1' in capsys.readouterr().out


def test_a_slow_question_is_stopped_and_charged(site):
    async def hang():
        await asyncio.sleep(30)

    s = site(hang, question_seconds=0.2)
    assert s.ask()[-1]["code"] == "timeout"
    assert s.spent == s.settings.reserve_micros


def test_every_price_is_known_and_costs_add_up():
    class Usage:
        input_tokens, cache_creation_input_tokens, cache_read_input_tokens, output_tokens = 1000, 1000, 1000, 1000

    assert PRICES["claude-opus-5-5"].micros(Usage) == 4000 + 5000 + 200 + 20000 + 1
    with pytest.raises(ValueError):
        Settings(model="claude-unknown")
