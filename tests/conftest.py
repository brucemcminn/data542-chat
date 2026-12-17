import json
import os

import boto3
import pytest
from moto import mock_aws
from starlette.testclient import TestClient

from app import Chat, create_app
from config import Settings
from fakes import FakeClaude, FakeData, text
from store import Store

ORIGIN = "https://data542.com"


@pytest.fixture
def table(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        yield boto3.resource("dynamodb", region_name="us-west-2").create_table(
            TableName="data542-chat", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("pk", "sk")],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}])


class Site:
    """The whole app with a fake Claude and data server, called the way Lambda calls it."""

    def __init__(self, table, claude, **settings):
        self.settings = Settings(in_lambda=True, **settings)
        self.claude, self.data, self.table = claude, FakeData(), table
        self.store = Store(table, self.settings)
        self.http = TestClient(create_app(Chat(self.settings, self.store, self.data.http, claude.client)))

    def post(self, body, ip="203.0.113.7", **headers):
        headers = {"origin": ORIGIN, "content-type": "application/json",
                   "x-amzn-request-context": json.dumps({"http": {"sourceIp": ip}}), **headers}
        return self.http.post("/ask", content=body if isinstance(body, (str, bytes)) else json.dumps(body),
                              headers=headers)

    def ask(self, question="How hot was it?", conversation=None, ip="203.0.113.7"):
        """Returns the events of an answered question."""
        body = {"question": question}
        if conversation:
            body["conversation_id"] = conversation
        response = self.post(body, ip=ip)
        assert response.status_code == 200, response.text
        return [json.loads(line) for line in response.text.splitlines()]

    def items(self, prefix):
        return [i for i in self.table.scan()["Items"] if i["pk"].startswith(prefix)]

    @property
    def spent(self):
        return int(self.items("spend#")[0]["micros"])


@pytest.fixture
def site(table):
    def build(*replies, **settings):
        return Site(table, FakeClaude(*(replies or [text("It was 90 F.")])), **settings)
    return build
