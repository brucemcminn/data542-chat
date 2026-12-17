"""The DynamoDB table: daily counters, spending, and conversations.

Every item has a partition key (pk), a sort key (sk), and an expires_at time, after
which DynamoDB deletes it.

    pk                      sk      what it holds
    spend#2026-12-16        -       the day's spending in millionths of a dollar
    salt#2026-12-16         -       the random value used to scramble that day's IP addresses
    visits#2026-12-16#...   -       how many questions one visitor has asked
    conversation#...        001     one question, its SQL, its pictures, and its answer

A visitor's day follows their own time zone. Everyone shares the spending, so its day is Pacific time.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from config import Settings

HOME = ZoneInfo("America/Los_Angeles")
LAST_ZONE = timezone(timedelta(hours=-12))  # where each date ends last


class VisitorLimit(Exception):
    """This visitor has no questions left today."""


class DailyLimit(Exception):
    """Today's budget is used up."""


@dataclass(frozen=True)
class Turn:
    question: str
    answer: str
    sql: list[str]
    pictures: list[dict[str, str]] = field(default_factory=list)


def now() -> datetime:
    return datetime.now(timezone.utc)


def zone_for(name: object) -> ZoneInfo:
    """The time zone a browser reported, or Pacific time if it isn't a real one."""
    try:
        return ZoneInfo(name) if isinstance(name, str) and name else HOME
    except (KeyError, ValueError, OSError):
        return HOME


def today(zone: tzinfo = HOME) -> str:
    return now().astimezone(zone).date().isoformat()


def day_end(day: str, zone: tzinfo) -> datetime:
    return datetime.combine(date.fromisoformat(day) + timedelta(days=1), time(), zone)


def next_reset(zone: tzinfo = HOME) -> datetime:
    """Daily limits start over at midnight."""
    return day_end(today(zone), zone)


def _condition_failed(exc: ClientError) -> bool:
    return exc.response["Error"]["Code"] == "ConditionalCheckFailedException"


class Store:
    def __init__(self, table, settings: Settings):
        self.table = table
        self.settings = settings
        self._salt: tuple[str, bytes] | None = None

    def count_question(self, ip: str, zone: tzinfo = HOME) -> int:
        """Count one question for this visitor and return how many are left in their day."""
        limit = self.settings.visitor_questions
        day = today(zone)
        try:
            item = self.table.update_item(
                Key={"pk": f"visits#{day}#{self._scramble(ip, day)}", "sk": "-"},
                UpdateExpression="ADD questions :one SET expires_at = :expires",
                ConditionExpression="attribute_not_exists(questions) OR questions < :limit",
                ExpressionAttributeValues={":one": 1, ":limit": limit, ":expires": int(day_end(day, zone).timestamp())},
                ReturnValues="UPDATED_NEW",
            )["Attributes"]
        except ClientError as exc:
            if _condition_failed(exc):
                raise VisitorLimit from exc
            raise
        return limit - int(item["questions"])

    def reserve(self) -> str:
        """Set aside money for one question. Returns the day it was charged to."""
        day = today()
        reserve = self.settings.reserve_micros
        try:
            self.table.update_item(
                Key={"pk": f"spend#{day}", "sk": "-"},
                UpdateExpression="ADD micros :reserve SET expires_at = :expires",
                ConditionExpression="attribute_not_exists(micros) OR micros <= :room",
                ExpressionAttributeValues={
                    ":reserve": reserve, ":room": self.settings.daily_micros - reserve, ":expires": self._keep_until()},
            )
        except ClientError as exc:
            if _condition_failed(exc):
                raise DailyLimit from exc
            raise
        return day

    def settle(self, day: str, micros: int) -> bool:
        """Replace the reservation with the real cost. True if the day has no room for another question."""
        total = self.table.update_item(
            Key={"pk": f"spend#{day}", "sk": "-"},
            UpdateExpression="ADD micros :change",
            ExpressionAttributeValues={":change": micros - self.settings.reserve_micros},
            ReturnValues="UPDATED_NEW",
        )["Attributes"]["micros"]
        return int(total) > self.settings.daily_micros - self.settings.reserve_micros

    def busy_week(self, day: str) -> bool:
        """True once the seven days ending on this one cost too much. Then False for a week, so one email goes out."""
        last = date.fromisoformat(day)
        days = [(last - timedelta(days=n)).isoformat() for n in range(7)]
        items = [self.table.get_item(Key={"pk": f"spend#{d}", "sk": "-"}).get("Item", {}) for d in days]
        if any("week_alerted" in i for i in items):
            return False
        return sum(int(i.get("micros", 0)) for i in items) >= self.settings.week_micros \
            and self.first_alert(day, "week_alerted")

    def first_alert(self, day: str, kind: str = "alerted") -> bool:
        """True only the first time it is called for a day, so one email goes out."""
        try:
            self.table.update_item(
                Key={"pk": f"spend#{day}", "sk": "-"},
                UpdateExpression=f"SET {kind} = :yes",
                ConditionExpression=f"attribute_not_exists({kind})",
                ExpressionAttributeValues={":yes": True},
            )
        except ClientError as exc:
            if _condition_failed(exc):
                return False
            raise
        return True

    def load(self, conversation: str) -> list[Turn]:
        """The earlier questions in a conversation, oldest first. Empty if there are none."""
        items = self.table.query(
            KeyConditionExpression=Key("pk").eq(f"conversation#{conversation}"), ConsistentRead=True)["Items"]
        # DynamoDB can take a few days to delete an expired item.
        current = [i for i in items if i["expires_at"] > now().timestamp()]
        return [Turn(i["question"], i["answer"], list(i["sql"]), list(i.get("pictures", []))) for i in current]

    def save(self, conversation: str, number: int, turn: Turn, micros: int) -> None:
        self.table.put_item(
            Item={
                "pk": f"conversation#{conversation}", "sk": f"{number:03d}",
                "question": turn.question, "answer": turn.answer, "sql": turn.sql,
                "pictures": turn.pictures,
                "model": self.settings.model, "micros": micros,
                "asked_at": now().isoformat(timespec="seconds"), "expires_at": self._keep_until(),
            },
            ConditionExpression="attribute_not_exists(pk)",
        )

    def _keep_until(self) -> int:
        return int((now() + timedelta(days=self.settings.keep_days)).timestamp())

    def _scramble(self, ip: str, day: str) -> str:
        address = ipaddress.ip_address(ip)
        if address.version == 6:
            # One home or phone usually has a whole /64 of IPv6 addresses to itself.
            address = ipaddress.ip_network((address, 64), strict=False).network_address
        return hmac.new(self._salt_for(day), address.packed, hashlib.sha256).hexdigest()[:32]

    def _salt_for(self, day: str) -> bytes:
        if self._salt is None or self._salt[0] != day:
            key = {"pk": f"salt#{day}", "sk": "-"}
            fresh = secrets.token_hex(32)
            try:
                self.table.put_item(
                    Item={**key, "salt": fresh, "expires_at": int(day_end(day, LAST_ZONE).timestamp())},
                    ConditionExpression="attribute_not_exists(pk)")
            except ClientError as exc:
                if not _condition_failed(exc):
                    raise
                fresh = self.table.get_item(Key=key, ConsistentRead=True)["Item"]["salt"]
            self._salt = (day, bytes.fromhex(fresh))
        return self._salt[1]
