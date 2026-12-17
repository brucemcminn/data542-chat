"""Every limit, what is stored, and who may ask."""

import asyncio
import json
import re
import time
from datetime import datetime, timedelta, timezone

import pytest

import store
from conftest import ORIGIN
from fakes import claude_error, text

COST = 1000 * 4 + 100 * 20 + 1  # one fake Claude call on Opus 5.5, in millionths of a dollar


def test_visitor_limit(site):
    s = site(visitor_questions=2)
    assert s.ask()[-1]["questions_left_today"] == 1
    assert s.ask()[-1]["questions_left_today"] == 0
    refused = s.post({"question": "One more?"})
    assert refused.status_code == 429 and refused.json()["code"] == "visitor_limit"
    assert datetime.fromisoformat(refused.json()["resets_at"]) > datetime.now(timezone.utc)
    assert len(s.claude.requests) == 2
    s.ask(ip="203.0.113.8")  # someone else can still ask


def test_daily_spend_counts_the_real_cost(site):
    s = site()
    s.ask()
    s.ask()
    assert s.spent == 2 * COST


def test_daily_limit_and_one_email(site, capsys):
    s = site(daily_micros=100_000 + COST)  # room for two questions
    s.ask()
    assert "DailyLimitReached" not in capsys.readouterr().out
    s.ask()
    refused = s.post({"question": "One more?"})
    assert refused.status_code == 429 and refused.json()["code"] == "daily_limit"
    assert s.post({"question": "Another?"}).status_code == 429
    assert capsys.readouterr().out.count('"DailyLimitReached": 1') == 1
    assert len(s.claude.requests) == 2


def test_limits_start_over_the_next_day(site, monkeypatch):
    s = site(visitor_questions=1)
    s.ask()
    assert s.post({"question": "Again?"}).status_code == 429
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    monkeypatch.setattr(store, "now", lambda: tomorrow)
    s.ask()


@pytest.mark.parametrize("zone, midnight", [
    ("America/Los_Angeles", "2026-12-18T08:00Z"), ("America/New_York", "2026-12-18T05:00Z"),
    ("Asia/Calcutta", "2026-12-18T18:30Z"), ("Pacific/Kiritimati", "2026-12-18T10:00Z"),
    (None, "2026-12-18T08:00Z"), ("Not/AZone", "2026-12-18T08:00Z"), ("../../etc/passwd", "2026-12-18T08:00Z"),
    ("America", "2026-12-18T08:00Z"), ("", "2026-12-18T08:00Z"), (7, "2026-12-18T08:00Z"),
])
def test_questions_start_over_at_the_visitors_midnight(site, monkeypatch, zone, midnight):
    s = site(visitor_questions=1)
    midnight = datetime.fromisoformat(midnight)
    body = {"question": "Hi", "timezone": zone}

    def at(when):
        monkeypatch.setattr(store, "now", lambda: when)
        return s.post(body)

    assert at(datetime(2026, 12, 17, 20, tzinfo=timezone.utc)).status_code == 200  # noon Pacific
    refused = at(midnight - timedelta(seconds=1))
    assert refused.status_code == 429 and datetime.fromisoformat(refused.json()["resets_at"]) == midnight
    assert at(midnight).status_code == 200


def test_last_nights_questions_do_not_count_today(site, monkeypatch):
    s = site(visitor_questions=1)
    evening = datetime(2026, 12, 17, 5, tzinfo=timezone.utc)  # 9 PM Wednesday, Pacific
    monkeypatch.setattr(store, "now", lambda: evening)
    s.ask()
    monkeypatch.setattr(store, "now", lambda: evening + timedelta(hours=15))  # noon Thursday
    s.ask()


def test_spending_starts_over_at_midnight_pacific(site, monkeypatch):
    s = site(daily_micros=100_000)
    midnight = datetime(2026, 7, 2, 7, tzinfo=timezone.utc)  # summer time
    monkeypatch.setattr(store, "now", lambda: midnight - timedelta(seconds=1))
    s.ask()
    refused = s.post({"question": "Hi", "timezone": "Asia/Tokyo"})
    assert refused.json()["code"] == "daily_limit"
    assert datetime.fromisoformat(refused.json()["resets_at"]) == midnight
    monkeypatch.setattr(store, "now", lambda: midnight)
    s.ask()


def test_one_email_for_a_busy_week(site, monkeypatch, capsys):
    s = site(week_micros=3 * COST)
    noon = datetime(2026, 12, 17, 20, tzinfo=timezone.utc)

    def emails(day):
        monkeypatch.setattr(store, "now", lambda: noon + timedelta(days=day))
        s.ask()
        return capsys.readouterr().out.count('"BusyWeek": 1')

    # The week is busy on its third question, and the next email waits until that one is seven days old.
    assert [emails(day) for day in (0, 1, 2, 2, 3, 8, 9)] == [0, 0, 1, 0, 0, 0, 1]


def test_spending_older_than_a_week_does_not_count(site, monkeypatch, capsys):
    s = site(week_micros=2 * COST)
    noon = datetime(2026, 12, 17, 20, tzinfo=timezone.utc)
    for day in (0, 7, 14):
        monkeypatch.setattr(store, "now", lambda: noon + timedelta(days=day))
        s.ask()
    assert "BusyWeek" not in capsys.readouterr().out


def test_money_is_set_aside_while_a_question_runs(site):
    s = site(daily_micros=250_000)
    s.store.reserve()
    s.store.reserve()
    with pytest.raises(store.DailyLimit):
        s.store.reserve()


def test_a_request_claude_rejects_costs_nothing(site):
    s = site(claude_error(529, "Overloaded"))
    s.ask()
    assert s.spent == 0


def test_conversation_limit(site):
    s = site(conversation_questions=2)
    conversation = s.ask()[-1]["conversation_id"]
    assert s.ask(conversation=conversation)[-1]["questions_left_here"] == 0
    refused = s.post({"question": "Third?", "conversation_id": conversation})
    assert refused.status_code == 409 and refused.json()["code"] == "conversation_full"
    assert int(s.items("visits#")[0]["questions"]) == 2  # a refused question isn't counted


def test_expired_conversation(site, monkeypatch):
    s = site()
    conversation = s.ask()[-1]["conversation_id"]
    later = datetime.now(timezone.utc) + timedelta(days=31)
    monkeypatch.setattr(store, "now", lambda: later)
    refused = s.post({"question": "Still there?", "conversation_id": conversation})
    assert refused.status_code == 404 and refused.json()["code"] == "conversation_gone"


def test_what_is_stored_and_for_how_long(site):
    s = site()
    s.ask("How hot was it?")
    everything = json.dumps(s.table.scan()["Items"], default=str)
    assert "203.0.113.7" not in everything
    assert all("expires_at" in i for i in s.table.scan()["Items"])
    turn = s.items("conversation#")[0]
    assert turn["question"] == "How hot was it?" and turn["answer"] == "It was 90 F." and turn["sql"] == []
    assert abs(int(turn["expires_at"]) - time.time() - 30 * 86400) < 60
    assert int(s.items("visits#")[0]["expires_at"]) - time.time() <= 25 * 3600
    assert int(s.items("salt#")[0]["expires_at"]) - time.time() <= 48 * 3600


def test_ip_codes(site):
    s = site()
    day, next_day = "2026-12-16", "2026-12-17"
    code = s.store._scramble("203.0.113.7", day)
    assert re.fullmatch("[0-9a-f]{32}", code)
    assert code == store.Store(s.table, s.settings)._scramble("203.0.113.7", day)  # same in every Lambda copy
    assert code != s.store._scramble("203.0.113.7", next_day)
    assert s.store._scramble("2001:db8::1", day) == s.store._scramble("2001:db8::ffff", day)
    assert s.store._scramble("2001:db8::1", day) != s.store._scramble("2001:db8:0:1::1", day)


def test_question_length(site):
    s = site()
    s.ask("x" * 500)
    refused = s.post({"question": "x" * 501})
    assert refused.status_code == 400 and refused.json()["code"] == "question_too_long"


@pytest.mark.parametrize("body, status", [
    ("", 400), ("not json", 400), ("[]", 400), ("null", 400), ({}, 400), ({"question": None}, 400),
    ({"question": "   "}, 400), ({"question": "Hi", "conversation_id": "../x"}, 400),
    ({"question": "Hi", "conversation_id": 7}, 400), ({"question": "Hi", "conversation_id": "0" * 32}, 404),
    ("x" * 9000, 413),
])
def test_bad_requests(site, body, status):
    s = site()
    assert s.post(body).status_code == status
    assert s.claude.requests == [] and s.table.scan()["Items"] == []


def test_other_sites_are_refused(site):
    s = site()
    assert s.post({"question": "Hi"}, origin="https://example.com").status_code == 403
    assert s.post({"question": "Hi"}, **{"content-type": "text/plain"}).status_code == 415
    assert s.http.post("/ask", json={"question": "Hi"}).status_code == 403
    assert s.http.get("/ask", headers={"origin": ORIGIN}).status_code == 405
    assert s.claude.requests == []


def test_off_switch(site):
    s = site(enabled=False)
    refused = s.post({"question": "Hi"})
    assert refused.status_code == 503 and refused.json()["code"] == "off"
    assert s.claude.requests == []


def test_a_visitor_who_leaves_stops_the_work(site):
    async def hang():
        await asyncio.sleep(30)

    s = site(hang)
    chat_app = s.http.app.routes[0].endpoint.__self__

    async def leave():
        stream = chat_app._stream("Hi", "0" * 32, [], s.store.reserve(), 9)
        assert json.loads(await anext(stream))["type"] == "status"
        await asyncio.sleep(0.1)
        await stream.aclose()

    started = time.monotonic()
    asyncio.run(leave())
    assert time.monotonic() - started < 5
    assert s.spent == s.settings.reserve_micros and s.items("conversation#") == []


def test_storage_failure_is_reported(site, monkeypatch, capsys):
    s = site(text("unused"))
    monkeypatch.setattr(s.store, "reserve", lambda: 1 / 0)
    response = s.post({"question": "Hi"})
    assert response.status_code == 500 and response.json()["code"] == "failed"
    assert '"Failures": 1' in capsys.readouterr().out
