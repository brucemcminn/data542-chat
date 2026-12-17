"""The DynamoDB table: daily counters, spending, and conversations.

Every item has a partition key (pk), a sort key (sk), and an expires_at time, after
which DynamoDB deletes it.

    pk                      sk      what it holds
    spend#2026-12-16        -       the day's spending in millionths of a dollar
    salt#2026-12-16         -       the random value used to scramble that day's IP addresses
    visitor#2026-12-16#...  -       how many questions one visitor has asked
    conversation#...        001     one question, its SQL, its pictures, and its answer
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from config import Settings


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


def today() -> str:
    return now().date().isoformat()


def next_reset() -> datetime:
    """Daily limits start over at midnight UTC."""
    return datetime.combine(now().date() + timedelta(days=1), time(), timezone.utc)


def _condition_failed(exc: ClientError) -> bool:
    return exc.response["Error"]["Code"] == "ConditionalCheckFailedException"


class Store:
    def __init__(self, table, settings: Settings):
        self.table = table
        self.settings = settings
        self._salt: tuple[str, bytes] | None = None

    def count_question(self, ip: str) -> int:
        """Count one question for this visitor and return how many are left today."""
        limit = self.settings.visitor_questions
        day = today()
        try:
            item = self.table.update_item(
                Key={"pk": f"visitor#{day}#{self._scramble(ip, day)}", "sk": "-"},
                UpdateExpression="ADD questions :one SET expires_at = :expires",
                ConditionExpression="attribute_not_exists(questions) OR questions < :limit",
                ExpressionAttributeValues={":one": 1, ":limit": limit, ":expires": int(next_reset().timestamp())},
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

    def first_alert(self, day: str) -> bool:
        """True only the first time it is called for a day, so one email goes out."""
        try:
            self.table.update_item(
                Key={"pk": f"spend#{day}", "sk": "-"},
                UpdateExpression="SET alerted = :yes",
                ConditionExpression="attribute_not_exists(alerted)",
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
                    Item={**key, "salt": fresh, "expires_at": int(next_reset().timestamp())},
                    ConditionExpression="attribute_not_exists(pk)")
            except ClientError as exc:
                if not _condition_failed(exc):
                    raise
                fresh = self.table.get_item(Key=key, ConsistentRead=True)["Item"]["salt"]
            self._salt = (day, bytes.fromhex(fresh))
        return self._salt[1]
